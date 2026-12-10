"""Unit tests for Memory++ v2: 200k budget preservation, LLM overflow no-retry, chunked map-reduce,
chapter index, and free-form thread kinds with separate pinned/lock_status flags."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from tavern.core import assembly, llm as core_llm
from tavern.core.presets import default_preset
from tavern.providers.base import ChatMessage, ProviderError

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tavern" / "builtin_plugins"))
from memory import prompts, recall, summaries, threads  # noqa: E402


def _msg(mid: str, role: str, text: str, depth: int, *, excluded: bool = False) -> dict:
    return {
        "id": mid,
        "role": role,
        "name": "Ann" if role == "assistant" else "User",
        "content": text,
        "depth": depth,
        "active_swipe": 0,
        "exclude_from_prompt": excluded,
    }


def test_assembly_never_drops_history_for_memory_reserve_when_total_fits():
    preset = default_preset()
    history = [_msg(f"m{i}", "user" if i % 2 == 0 else "assistant", f"Событие {i}", i) for i in range(12)]
    conditional = assembly.Extra(
        text="[Сюжет до сих пор]\nСтарое резюме",
        source="plugin:memory:plot",
        label="Сюжет до сих пор",
        if_dropped=True,
    )
    out = assembly.assemble(assembly.PromptInput(
        preset=preset,
        preset_id="default",
        members=[assembly.Member("c1", "Ann", {"name": "Ann"}, is_me=False, primary=True)],
        history=history,
        max_context_tokens=200_000,
        tail_from=history[-4]["id"],
        memory_reserve=30_000,
        extras=[conditional],
    ))
    sent_ids = [e.source.removeprefix("message:") for e in out.entries if e.source.startswith("message:")]
    assert sent_ids == [m["id"] for m in history]
    assert "plugin:memory:plot" not in [e.source for e in out.entries]


def test_assembly_ignores_excluded_messages_when_computing_left_out():
    preset = default_preset()
    history = [
        _msg("m0", "user", "Скрытое системное", 0, excluded=True),
        _msg("m1", "user", "Первое видимое", 1),
        _msg("m2", "assistant", "Второе видимое", 2),
    ]
    conditional = assembly.Extra(
        text="[Сюжет]",
        source="plugin:memory:plot",
        label="Сюжет",
        if_dropped=True,
    )
    out = assembly.assemble(assembly.PromptInput(
        preset=preset,
        preset_id="default",
        members=[assembly.Member("c1", "Ann", {"name": "Ann"}, is_me=False, primary=True)],
        history=history,
        max_context_tokens=200_000,
        extras=[conditional],
    ))
    assert "plugin:memory:plot" not in [e.source for e in out.entries]


def test_generate_json_does_not_retry_on_context_overflow():
    calls = 0

    class OverflowProvider:
        async def generate(self, messages, **kwargs):
            nonlocal calls
            calls += 1
            raise ProviderError("prompt is too long: exceeds input token budget", upstream_status=400)

        async def aclose(self):
            pass

    async def run():
        client = core_llm.LLMClient(OverflowProvider(), model="m")
        with pytest.raises(ProviderError) as exc:
            await client.generate_json([ChatMessage("user", "hello")], schema={"type": "object"})
        assert core_llm.is_context_overflow(exc.value)
        assert calls == 1  # did NOT retry without response_format

    import asyncio
    asyncio.run(run())


def test_summaries_chunked_map_reduce_and_shrink_on_overflow():
    seen_prompts: list[str] = []

    class ChunkedLLM:
        def __init__(self):
            self.fail_first = True

        async def generate_json(self, messages, *, schema=None):
            joined = "\n".join(m.content for m in messages)
            seen_prompts.append(joined)
            if self.fail_first:
                self.fail_first = False
                raise ProviderError("context length exceeded (400)", upstream_status=400)
            if schema is prompts.CHUNK_SCHEMA:
                return {"notes": "Герои встретились в таверне, договорились о маршруте через перевал и купили лошадей."}
            return {
                "title": "Перевал и сделка",
                "gist": "Герои заключили сделку в таверне и выдвинулись к перевалу.",
                "summary": "Анна и Марк встретились в таверне у старого тракта, договорились идти через северный перевал "
                           "вместе и приобрели двух лошадей перед закатом.",
            }

    # Build a long chapter exceeding budget=1500 so chunking is forced
    path = [_msg(f"m{i}", "user" if i % 2 == 0 else "assistant",
                 f"Длинная реплика номер {i}: " + ("дорога таверна караван серебро " * 25), i)
            for i in range(16)]
    placed = type("P", (), {"lo": 0, "hi": len(path) - 1, "row": {"id": "ch1"}})()

    import asyncio
    result = asyncio.run(summaries.summarize(ChunkedLLM(), path, placed, "", 500, budget=1500))
    assert result["title"] == "Перевал и сделка"
    assert "сделку" in result["gist"]
    assert "перевал" in result["summary"]
    assert len(seen_prompts) >= 3  # 1 overflow retry + >=2 chunk map steps + merge


def test_chapter_index_and_freeform_threads():
    path = [_msg(f"m{i}", "user" if i % 2 == 0 else "assistant", f"**Реплика** {i}", i) for i in range(6)]
    p1 = type("P", (), {"lo": 0, "hi": 2, "row": {"id": "c1", "state": "summarized", "title": "Таверна",
                                                   "gist": "Договорились о походе."}})()
    p2 = type("P", (), {"lo": 3, "hi": 5, "row": {"id": "c2", "state": "raw", "title": "", "gist": ""}})()
    idx = recall.chapter_index([p1, p2], {"c1": {"text": "Длинный пересказ."}}, path, max_tokens=500)
    assert "Глава 1 (№1–3) «Таверна»: Договорились о походе." in idx
    assert "Глава 2 (№4–6): Реплика 3" in idx
    assert "**" not in idx  # markdown stripped from preview

    assert threads.clean_kind("  сделка с гильдией  ") == "сделка с гильдией"
    assert threads.kind_label("promise") == "обещание"
    assert threads.kind_label("клятва крови") == "клятва крови"
    assert threads.is_quest("Задание гильдии") is True
    assert threads.is_secret("Тайна склепа") is True


def test_strict_prompt_token_budgets_under_tight_limits():
    """All prompt builders strictly respect tight `max_tokens` even with 40 open threads or long messages."""
    from tavern.core.prompt import estimate_tokens

    msgs = [_msg(f"m{i}", "user" if i % 2 == 0 else "assistant",
                 f"Длинное русское сообщение номер {i}. " + ("Подробное описание сцены в архиве. " * 25), i)
            for i in range(15)]
    people = [{"code": f"C{i}", "name": f"Персонаж {i}"} for i in range(1, 6)]
    open_threads = [
        {"code": f"T{i}", "id": f"id{i}", "kind": "обещание", "who": "Персонаж 1", "to": "Персонаж 2",
         "status": "active", "quote": f"Я клянусь выполнить задание номер {i} любой ценой в этом архиве! " * 3}
        for i in range(1, 41)
    ]
    lines = prompts.thread_lines(msgs, "Герой", max_tokens=2000)

    for cap in (600, 900, 1200):
        t_msgs = prompts.thread_messages(lines, people, open_threads, max_tokens=cap)
        t_total = sum(estimate_tokens(m.content) for m in t_msgs)
        assert t_total <= cap + 120, f"thread_messages exceeded cap {cap}: {t_total}"

        s_msgs, _ = prompts.summary_messages(msgs, "Прошлый пересказ " * 40, 200, max_tokens=cap)
        s_total = sum(estimate_tokens(m.content) for m in s_msgs)
        assert s_total <= cap + 120, f"summary_messages exceeded cap {cap}: {s_total}"

        c_msgs, _ = prompts.chunk_summary_messages(msgs[:6], 1, 3, max_tokens=cap)
        c_total = sum(estimate_tokens(m.content) for m in c_msgs)
        assert c_total <= cap + 120, f"chunk_summary_messages exceeded cap {cap}: {c_total}"

        known = [{"code": f"F{i}", "name": f"Лицо {i}", "aliases": [], "card": "Длинная карточка " * 20, "locked": False}
                 for i in range(1, 10)]
        f_msgs, _ = prompts.face_messages(lines, ["Герой", "Анна"], known, 150, max_tokens=cap)
        f_total = sum(estimate_tokens(m.content) for m in f_msgs)
        assert f_total <= cap + 120, f"face_messages exceeded cap {cap}: {f_total}"

        l_people = [{"code": f"C{i}", "name": f"Герой {i}", "card": "Карточка " * 30, "old": "Старый слой " * 30}
                    for i in range(1, 5)]
        l_msgs, _ = prompts.layer_messages("\n".join(lines), l_people, [], 150, max_tokens=cap)
        l_total = sum(estimate_tokens(m.content) for m in l_msgs)
        assert l_total <= cap + 150, f"layer_messages exceeded cap {cap}: {l_total}"


@pytest.mark.anyio
async def test_threads_and_summaries_recover_from_tight_400_token_budget():
    """Fake provider rejecting prompts > 950 tokens with proxy 400 error succeeds via shrinking & chunking."""
    from tavern.core.prompt import estimate_tokens

    class StrictBudgetLLM:
        def __init__(self, limit: int) -> None:
            self.limit = limit
            self.calls = 0

        async def generate_json(self, messages, *, schema=None, **kwargs):
            self.calls += 1
            total = sum(estimate_tokens(m.content) for m in messages)
            if total > self.limit:
                raise ProviderError(
                    "Provider returned 400: prompt is too long: newest complete turn exceeds the estimated input token budget",
                    upstream_status=400, reason="request",
                )
            if schema is prompts.CHUNK_SCHEMA:
                return {"notes": "Герои договорились встретиться в архиве и обсудили карту."}
            if schema is prompts.SUMMARY_SCHEMA:
                return {"title": "Встреча в архиве", "gist": "Герои договорились о плане.",
                        "summary": "Герои долго беседовали в архиве башни и составили подробный план дальнейших действий."}
            if schema is prompts.THREAD_SCHEMA:
                return {"new": [], "changes": []}
            return {"layers": [], "now_lines": []}

    msgs = [_msg(f"m{i}", "user" if i % 2 == 0 else "assistant",
                 f"Реплика {i}: " + ("Сильваннета и герой обсуждают тайны архива и старую карту. " * 18), i)
            for i in range(12)]
    p = type("P", (), {"lo": 0, "hi": len(msgs) - 1, "row": {"id": "c1", "state": "raw"}})()
    llm = StrictBudgetLLM(limit=950)
    shrunk_to: list[int] = []
    res = await summaries.summarize(llm, msgs, p, "Предыдущий пересказ " * 30, 180,
                                    budget=6000, on_shrink=shrunk_to.append)
    assert res["title"] == "Встреча в архиве"
    assert len(shrunk_to) >= 1 and shrunk_to[-1] < 6000

    # threads.ask also shrinks below MIN_INPUT_TOKENS down to EMERGENCY_MIN_TOKENS
    t_llm = StrictBudgetLLM(limit=950)
    open_threads = [
        {"code": f"T{i}", "id": f"t{i}", "kind": "клятва", "who": "Анна", "to": "",
         "status": "active", "quote": "Я клянусь защищать башню до последнего вздоха! " * 2}
        for i in range(1, 35)
    ]
    req = {"messages": msgs[:4], "lines": prompts.thread_lines(msgs[:4], "Герой", max_tokens=4000),
           "people": [{"code": "C1", "name": "Анна"}], "open": open_threads, "quests": True}
    t_shrunk: list[int] = []
    t_res = await threads.ask(t_llm, req, budget=6000, on_shrink=t_shrunk.append)
    assert t_res == {"new": [], "changes": []}
    assert len(t_shrunk) >= 1


def test_diaglog_activity_file_logging_and_clear(tmp_path):
    """`diaglog` records structured entries to ring + `memory.log`, tracks live activity, and clears cleanly."""
    from tavern.builtin_plugins.memory import diaglog

    api = type("StubAPI", (), {
        "ctx": type("Ctx", (), {"paths": type("Paths", (), {"logs": tmp_path})()})(),
        "log": type("L", (), {"info": lambda *a, **k: None, "warning": lambda *a, **k: None})(),
        "notify": lambda *a, **k: None,
    })()

    diaglog.clear(api, all_chats=True)
    diaglog.info(api, "summary", "start", "Начат пересказ главы 1", chat_id="chat-1", chapter_no=1)
    diaglog.error(api, "llm", "err", "Provider returned 400", chat_id="chat-1", status=400)
    diaglog.set_activity(api, "chat-1", stage="summary", chapter_id="c1", chapter_no=1, detail="чанк 1/3")

    act = diaglog.get_activity("chat-1")
    assert act is not None and act["stage"] == "summary" and act["chapter_no"] == 1
    assert (tmp_path / "memory.log").exists()
    entries = diaglog.list_entries(api, chat_id="chat-1")
    assert len(entries) == 2
    errs = diaglog.list_entries(api, chat_id="chat-1", level="ERROR")
    assert len(errs) == 1 and errs[0]["data"]["status"] == 400

    diaglog.clear_activity(api, "chat-1")
    assert diaglog.get_activity("chat-1") is None
    assert diaglog.clear(api, chat_id="chat-1") == 2


def test_layers_garbage_filter_and_2_char_batching():
    """`_is_garbage_layer` rejects filler/no-change replies, and `layers.make` batches 5 chars into 3 calls."""
    import asyncio
    from tavern.builtin_plugins.memory import layers

    assert layers._is_garbage_layer("") is True
    assert layers._is_garbage_layer("Без изменений.") is True
    assert layers._is_garbage_layer("Персонаж не изменился в этой сцене.") is True
    assert layers._is_garbage_layer("No significant changes.") is True
    assert layers._is_garbage_layer("Сириэлен ранена в плечо и больше не доверяет Сильваннете.") is False

    calls = []

    class FakeLayerLLM:
        async def generate_json(self, messages, *, schema=None):
            calls.append(messages[-1].content)
            return {
                "layers": [{"who": "C1", "text": "Без изменений."},
                           {"who": "C2", "text": "Герой получил ключ от башни и настороженно относится к магу."}],
                "now_lines": [],
            }

    people = [
        {"code": f"C{i}", "target": f"t{i}", "name": f"Герой{i}", "card": "Описание", "old": ""}
        for i in range(1, 6)
    ]
    progress = []
    got_layers, got_now = asyncio.run(layers.make(
        FakeLayerLLM(),
        "Сцена в башне. Все пятеро персонажей обсуждают ключ.",
        people, [], 250,
        on_progress=progress.append,
    ))
    assert len(calls) == 3  # 5 characters batched by MAX_PEOPLE_PER_CALL=2 -> 2 + 2 + 1
    assert len(progress) == 3 and "(1/3)" in progress[0] and "(3/3)" in progress[2]
    assert "t1" not in got_layers  # filtered out as garbage ("Без изменений.")
    assert "t2" in got_layers
    assert got_now == {}


def test_recall_defaults_to_memory_model_and_threads_split_before_truncate():
    """Recall uses Memory++ lightweight model by default (not heavy chat model); `threads.ask` raises on overflow when `allow_shrink=False`."""
    import asyncio
    import pytest
    from tavern.builtin_plugins.memory import threads, work
    from tavern.providers.base import ProviderError

    class StubAPI:
        def __init__(self, settings):
            self.settings = settings
            self.ctx = type("Ctx", (), {"db": None})()

    # Default (no recall_model_source set) -> uses Memory++ model
    c_default = work.Clients(StubAPI({"memory_connection": "conn-fast", "memory_model_name": "4-hydrogen-low"}), None)
    assert c_default.which("recall") == ("conn-fast", "4-hydrogen-low")
    # Explicit "chat" -> uses chat model ("", "")
    c_chat = work.Clients(StubAPI({"memory_connection": "conn-fast", "memory_model_name": "4-hydrogen-low", "recall_model_source": "chat"}), None)
    assert c_chat.which("recall") == ("", "")

    # `threads.ask(..., allow_shrink=False)` propagates 400 overflow immediately so `_run_chunks` can split the chunk
    calls = 0

    class OverflowLLM:
        async def generate_json(self, messages, *, schema=None):
            nonlocal calls
            calls += 1
            raise ProviderError("prompt is too long: newest complete turn exceeds the estimated input token budget",
                                reason="request", upstream_status=400)

    req = {"lines": ["№1 А: тест"], "people": [{"code": "C1", "name": "А"}], "open": [], "quests": True}
    with pytest.raises(ProviderError):
        asyncio.run(threads.ask(OverflowLLM(), req, budget=4000, allow_shrink=False))
    assert calls == 1  # raised immediately without truncating in place




