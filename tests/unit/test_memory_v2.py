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
