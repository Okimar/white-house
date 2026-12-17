"""Deterministic prompt assembly under fixed context window with lorebooks, Memory++ and token calibration.

Identical requests (regenerate, retry, or delete-and-resend of the same message) must send the exact same
chat history slice, lorebook entries, and memory blocks to the model — never jumping between e.g. 400 and 415
messages. Normal forward turns must keep sticky/cooldown/every/chance/recall working as before.
"""

from __future__ import annotations

import asyncio
import json

from tavern.core import assembly, tokens
from tavern.core.presets import default_preset
from tests.integration.test_memory_chapters import chapter_chat
from tests.integration.test_memory_plugin import idle
from tests.integration.test_memory_summaries import models_on


async def _wait(ctx, response) -> str:
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    await asyncio.wait([ctx.runs.get(run_id).task], timeout=10)
    return run_id


async def _setup_lore_chat(client, ctx, *, window: int = 1600):
    ann = (await client.post("/api/characters", json={
        "name": "Лира", "description": "Помощница в таверне.", "first_mes": "Привет!",
    })).json()
    conn = (await client.post("/api/connections", json={
        "name": "fake", "base_url": "http://llm/v1", "model": "m",
        "params": {"max_context_tokens": window, "max_tokens": 200},
    })).json()
    await client.put("/api/settings", json={"active_connection": conn["id"]})
    chat = (await client.post("/api/chats", json={"character_id": ann["id"]})).json()["chat"]
    chat_id = chat["id"]

    # Populate enough history so trimming under `window` is active
    for i in range(1, 35):
        role = "user" if i % 2 else "assistant"
        ctx.chats.add_message(
            chat_id, role=role,
            content=f"Реплика {i}: длинный текст для заполнения контекста окна модели и проверки обрезки истории.",
            parent_id=ctx.chats.get_chat(chat_id)["leaf_id"],
            name="Элана" if role == "user" else "Лира",
        )

    # Lorebook combining chance<100, weighted groups, sticky, cooldown, and periodic always (`every`)
    book = (await client.post("/api/lorebooks", json={"name": "Аркантея"})).json()["id"]
    blocks = [
        {"title": "Шанс-1", "content": "Случайная запись один. " * 20, "keywords": ["башня"], "chance": 50, "sticky": 2},
        {"title": "Шанс-2", "content": "Случайная запись два. " * 25, "keywords": ["башня"], "chance": 50, "sticky": 1,
         "rules": {"cooldown": 2}},
        {"title": "Погода-дождь", "content": "Проливной дождь над башней. " * 15, "keywords": ["башня"],
         "rules": {"groups": ["weather"], "weight": 50}},
        {"title": "Погода-туман", "content": "Густой туман укрыл долину. " * 30, "keywords": ["башня"],
         "rules": {"groups": ["weather"], "weight": 50}},
        {"title": "Периодика", "content": "Напоминание через ход. " * 20, "mode": "always", "every": 1},
    ]
    for b in blocks:
        r = await client.post(f"/api/lorebooks/{book}/blocks", json=b)
        assert r.status_code == 201, r.text
    await client.put("/api/lorebook-uses", json={"scope": "chat", "target": chat_id, "lorebook_ids": [book]})
    return ann, chat_id


async def test_identical_requests_with_lorebooks_send_exact_same_prompt(client, ctx, fake_llm):
    _, chat_id = await _setup_lore_chat(client, ctx, window=1600)

    # First send
    fake_llm.queue("Ответ 1")
    await _wait(ctx, await client.post(f"/api/chats/{chat_id}/send", json={"text": "Идём в башню сейчас"}))
    baseline = fake_llm.requests[-1]["messages"]

    # 1. Regenerating 4 times on the exact same history must send the exact same prompt every time
    for i in range(4):
        fake_llm.queue(f"Вариант {i + 2}")
        await _wait(ctx, await client.post(f"/api/chats/{chat_id}/regenerate"))
        assert fake_llm.requests[-1]["messages"] == baseline, f"Prompt drifted on regenerate #{i + 1}"

    # 2. Deleting the reply + last user message and resending the exact same text must also match
    msgs = (await client.get(f"/api/chats/{chat_id}/messages")).json()["messages"]
    await client.delete(f"/api/messages/{msgs[-1]['id']}")
    await client.delete(f"/api/messages/{msgs[-2]['id']}")
    fake_llm.queue("Повтор после удаления")
    await _wait(ctx, await client.post(f"/api/chats/{chat_id}/send", json={"text": "Идём в башню сейчас"}))
    assert fake_llm.requests[-1]["messages"] == baseline, "Prompt drifted on delete-and-resend of identical text"

    # 3. Advancing to a genuinely new turn increments generation normally (`every=1` toggles off on turn 2)
    gen_before = ctx.chats.get_chat(chat_id)["meta"].get("generation")
    fake_llm.queue("Следующий ход")
    await _wait(ctx, await client.post(f"/api/chats/{chat_id}/send", json={"text": "Обычное сообщение следующего хода"}))
    gen_after = ctx.chats.get_chat(chat_id)["meta"].get("generation")
    assert gen_after == gen_before + 1


async def test_identical_requests_with_memory_and_active_recall_send_exact_same_prompt(client, ctx, fake_llm):
    setup, chat_id, _ = await chapter_chat(client, ctx, fake_llm, 24, {12: "*** Глава"}, run=False, window=1800)
    await models_on(client, summaries=True, recall=True, recall_mode="always", memory_percent=15, memory_tokens=300)

    # Create summary for chapter 1 during idle
    fake_llm.queue(json.dumps({
        "title": "Тайная сделка",
        "gist": "Герои заключили сделку у старой пристани.",
        "summary": "Под покровом ночи герои договорились о секретном пароле у пристани и обменялись ключами.",
    }))
    await idle(ctx, chat_id)

    # First send: recall LLM returns a brief + chapter C1, then main model replies.
    # If recall were mistakenly re-run on regenerate/retry, the queued different recall payload would alter the prompt!
    recall_payload_1 = json.dumps({
        "done": True,
        "brief": "У пристани герои договорились о пароле и обменялись ключами.",
        "chapters": [{"id": "C1", "mode": "summary"}],
        "faces": [],
        "threads": [],
    })
    fake_llm.queue(recall_payload_1, "Первый ответ модели")
    await _wait(ctx, await client.post(f"/api/chats/{chat_id}/send", json={"text": "Вспомни сделку у пристани"}))
    # Last request is the main chat generation (not the recall call)
    baseline = fake_llm.requests[-1]["messages"]
    calls_after_first = len(fake_llm.requests)

    # Regenerate 3 times: recall must hit same-turn cache (0 extra recall LLM calls) and prompt must be identical
    for i in range(3):
        fake_llm.queue(f"Перегенерация {i + 1}")
        await _wait(ctx, await client.post(f"/api/chats/{chat_id}/regenerate"))
        assert fake_llm.requests[-1]["messages"] == baseline, f"Memory prompt drifted on regenerate #{i + 1}"
    assert len(fake_llm.requests) == calls_after_first + 3  # strictly 1 main call per regenerate, 0 recall re-runs

    # Delete reply + last user message and resend the exact same text -> still identical prompt & 0 recall re-runs
    msgs = (await client.get(f"/api/chats/{chat_id}/messages")).json()["messages"]
    await client.delete(f"/api/messages/{msgs[-1]['id']}")
    await client.delete(f"/api/messages/{msgs[-2]['id']}")
    fake_llm.queue("Повторный ответ")
    await _wait(ctx, await client.post(f"/api/chats/{chat_id}/send", json={"text": "Вспомни сделку у пристани"}))
    assert fake_llm.requests[-1]["messages"] == baseline
    assert len(fake_llm.requests) == calls_after_first + 4


def test_token_ratio_deadband_holds_steady_under_minor_noise():
    learned = tokens.learn(None, 50_000, 52_500)
    assert learned == 1.05
    # +/- 2% jitter around 1.05 must NOT drift the ratio (keeps 100k window steady)
    assert tokens.learn(learned, 50_000, 53_500) == learned  # seen=1.07 (+1.9%)
    assert tokens.learn(learned, 50_000, 51_500) == learned  # seen=1.03 (-1.9%)
    # Real shift >= 3% still adapts
    shifted = tokens.learn(learned, 50_000, 60_000)  # seen=1.20 (+14%)
    assert shifted is not None and shifted > learned


def test_unused_memory_reserve_returned_to_history_when_no_conditional_memory_qualifies():
    preset = default_preset()
    ann = assembly.Member("ann", "Ann", {"name": "Ann", "description": "Ann is kind."}, primary=True)
    msgs = [
        {"id": f"m{i}", "role": "user" if i % 2 == 0 else "assistant",
         "content": f"сообщение {i} " + "слово " * 30, "depth": i, "name": ""}
        for i in range(30)
    ]
    # Conditional extra covers m29 (newest message), which is NOT dropped -> chosen is empty!
    unqualified = assembly.Extra(
        text="Не должно попасть", source="plugin:memory:piece:29", label="Отрывок 29",
        covers=("m29", "m29"),
    )
    plain = assembly.assemble(assembly.PromptInput(
        preset=preset, preset_id="p", members=[ann], history=msgs, max_context_tokens=1000,
    ))
    with_unqualified = assembly.assemble(assembly.PromptInput(
        preset=preset, preset_id="p", members=[ann], history=msgs, max_context_tokens=1000,
        memory_reserve=300, extras=[unqualified],
    ))
    assert with_unqualified.dropped["messages"] == plain.dropped["messages"]
    assert [m.content for m in with_unqualified.messages] == [m.content for m in plain.messages]


async def test_memory_cannot_bust_prompt_prefix_cache_until_connection_reset_cache(client, ctx, fake_llm):
    setup, chat_id, ids = await chapter_chat(client, ctx, fake_llm, 20, {12: "*** Глава"}, run=True, window=150_000)
    conn_id = setup["conn"]["id"]
    ann_id = setup["ann"]["id"]
    await client.post(f"/api/chats/{chat_id}/members", json={"character_id": ann_id})
    await models_on(client, summaries=True, development=True, threads=True, faces=True, recall=True, recall_mode="off")

    # Confirm catalog exposes preserve_cache in group "cache" for all kinds (openai, gemini, anthropic)
    catalog = (await client.get("/api/connections/catalog")).json()
    spec = next(p for p in catalog["settings"]["params"] if p["id"] == "preserve_cache")
    assert spec["group"] == "cache" and spec["default"] is True and spec["send"] is False
    assert set(spec["kinds"]) == {"openai", "gemini", "anthropic"}

    # Turn 1: establish initial frozen prefix (before background updates arrive)
    fake_llm.queue("Ответ хода 1")
    await _wait(ctx, await client.post(f"/api/chats/{chat_id}/send", json={"text": "Первый ход сессии"}))
    saw1 = (await client.get(f"/api/messages/{(await client.get(f'/api/chats/{chat_id}/messages')).json()['messages'][-1]['id']}/prompt")).json()
    first_msg_idx_1 = next(i for i, e in enumerate(saw1["entries"]) if e["source"].startswith("message:"))
    prefix_1 = [(e["role"], e["source"], e["text"]) for e in saw1["entries"][:first_msg_idx_1]]

    # Simulate Memory++ background updates (new development layer, new pinned vow, new active thread, new summary)
    from tavern.builtin_plugins.memory import pieces as mem_pieces, store
    store.put_anchored(ctx.db, chat_id, "development", ann_id, "Анна стала гораздо осторожнее после башни.",
                       ids[5], by="auto")
    vow = store.new_thread(chat_id, "vow", ann_id, "Никогда не бросать спутников в беде", ids[5],
                           pinned=True, importance=3, keywords=mem_pieces.keywords("Никогда не бросать спутников в беде"))
    store.put_thread(ctx.db, vow)
    promise_quote = "Вернуть серебряный медальон на рассвете"
    promise = store.new_thread(chat_id, "promise", ann_id, promise_quote, ids[6],
                               pinned=False, importance=2, keywords=mem_pieces.keywords(promise_quote))
    store.put_thread(ctx.db, promise)
    ch = store.chapter_rows(ctx.db, chat_id)[0]
    store.put_summary(ctx.db, chat_id, ch["id"], "Герои нашли серебряный медальон в старой башне.", "h1", by="auto")

    # Turn 2: mention the promise — dynamic thread MUST go after cached history (at depth=1),
    # while the prefix BEFORE history stays 100% BIT-FOR-BIT IDENTICAL to Turn 1 (zero KV-cache bust!)
    fake_llm.queue("Ответ хода 2")
    await _wait(ctx, await client.post(f"/api/chats/{chat_id}/send", json={"text": "Помнишь про серебряный медальон на рассвете?"}))
    saw2 = (await client.get(f"/api/messages/{(await client.get(f'/api/chats/{chat_id}/messages')).json()['messages'][-1]['id']}/prompt")).json()
    first_msg_idx_2 = next(i for i, e in enumerate(saw2["entries"]) if e["source"].startswith("message:"))
    prefix_2 = [(e["role"], e["source"], e["text"]) for e in saw2["entries"][:first_msg_idx_2]]
    assert prefix_2 == prefix_1, "Memory++ mutated the prompt prefix and invalidated the KV-cache!"

    # Dynamic thread still reached the model — placed AFTER cached history (near the end)
    thread_idx = next(i for i, e in enumerate(saw2["entries"]) if e["source"].startswith("plugin:memory:threads:"))
    assert thread_idx > first_msg_idx_2, "Dynamic threads must be injected after cached history!"

    # Explicit user action: click «Сбросить кэш» in Подключения -> POST /api/connections/{id}/reset-cache
    reset_resp = await client.post(f"/api/connections/{conn_id}/reset-cache", json={})
    assert reset_resp.status_code == 200, reset_resp.text
    assert reset_resp.json() == {"connection_id": conn_id, "epoch": 1}

    # Turn 3: now the freshly updated development layer, pinned vow, and chapter index enter the prefix!
    fake_llm.queue("Ответ хода 3")
    await _wait(ctx, await client.post(f"/api/chats/{chat_id}/send", json={"text": "Идём дальше"}))
    saw3 = (await client.get(f"/api/messages/{(await client.get(f'/api/chats/{chat_id}/messages')).json()['messages'][-1]['id']}/prompt")).json()
    first_msg_idx_3 = next(i for i, e in enumerate(saw3["entries"]) if e["source"].startswith("message:"))
    prefix_3_text = "\n".join(e["text"] for e in saw3["entries"][:first_msg_idx_3])
    assert "Анна стала гораздо осторожнее после башни." in prefix_3_text
    assert "Никогда не бросать спутников в беде" in prefix_3_text
    assert "Герои нашли серебряный медальон" in prefix_3_text

    # Unknown connection id returns 404
    assert (await client.post("/api/connections/no-such-conn/reset-cache", json={})).status_code == 404


async def test_larger_context_window_strictly_sends_more_messages_with_lore_memory_and_braille(client, ctx, fake_llm):
    """Regression check: 15k -> 50k -> 100k context limits must strictly send MORE chat messages
    (and drop FEWER) even with lorebooks, Memory++ (15% reserve), and Braille-space prompt regex active."""
    ann = (await client.post("/api/characters", json={
        "name": "Лира", "description": "Помощница в таверне.", "first_mes": "Привет!",
    })).json()
    conn = (await client.post("/api/connections", json={
        "name": "fake", "base_url": "http://llm/v1", "model": "m",
        "params": {"max_context_tokens": 15_000, "max_tokens": 1000},
    })).json()
    conn_id = conn["id"]
    await client.put("/api/settings", json={"active_connection": conn_id})
    chat = (await client.post("/api/chats", json={"character_id": ann["id"]})).json()["chat"]
    chat_id = chat["id"]

    # Add Braille-blank prompt regex (replaces spaces with \u2800 on outgoing prompt)
    r_rule = await client.post("/api/regex/rules", json={
        "name": "Braille spaces",
        "find": "/ /g",
        "replace": "\u2800",
        "scope": "global",
        "when": "prompt",
        "places": ["user", "assistant"],
        "enabled": True,
    })
    assert r_rule.status_code == 201, r_rule.text

    # Add a lorebook and Memory++ with a short summary + 15% memory_percent
    book = (await client.post("/api/lorebooks", json={"name": "Аркантея"})).json()["id"]
    await client.post(f"/api/lorebooks/{book}/blocks", json={
        "title": "Замок", "content": "Старый замок стоит на вершине скалы у моря. " * 20,
        "keywords": ["замок"], "mode": "keywords",
    })
    await client.put("/api/lorebook-uses", json={"scope": "chat", "target": chat_id, "lorebook_ids": [book]})
    assert (await client.post("/api/plugins/memory/enable", json={})).status_code == 200
    await models_on(client, summaries=True, recall=False, memory_percent=15, memory_tokens=500)

    # Populate 240 substantial RP messages (~450 tokens each with Braille spaces ≈ 110k+ total)
    paragraph = "Мы шли через старый замок вдоль длинного каменного коридора, обсуждая дальнейший план действий. " * 9
    for i in range(1, 241):
        role = "user" if i % 2 else "assistant"
        ctx.chats.add_message(
            chat_id, role=role,
            content=f"Ход {i}: {paragraph}",
            parent_id=ctx.chats.get_chat(chat_id)["leaf_id"],
            name="Элана" if role == "user" else "Лира",
        )

    # Set a short Memory++ plot summary so conditional memory triggers (`chosen` non-empty)
    from tavern.builtin_plugins.memory import store
    leaf_id = ctx.chats.get_chat(chat_id)["leaf_id"]
    store.put_plot(ctx.db, chat_id, "Герои добрались до старого замка у моря.", leaf_id, "h1", by="auto")

    async def measure(window: int) -> tuple[int, int, int]:
        upd = await client.put(f"/api/connections/{conn_id}", json={
            "params": {"max_context_tokens": window, "max_tokens": 1000},
        })
        assert upd.status_code == 200, upd.text
        # Reset cache & ratio so each measurement uses clean base estimator
        await client.post(f"/api/connections/{conn_id}/reset-cache", json={})
        fake_llm.queue(f"Ответ при окне {window}")
        await _wait(ctx, await client.post(f"/api/chats/{chat_id}/send", json={"text": f"Проверка окна {window} у замка"}))
        msgs = (await client.get(f"/api/chats/{chat_id}/messages")).json()["messages"]
        prompt = (await client.get(f"/api/messages/{msgs[-1]['id']}/prompt")).json()
        sent_chat_msgs = [e for e in prompt["entries"] if e["kind"] == "message" and e["source"].startswith("message:")]
        dropped_msgs = prompt["meta"]["dropped"]["messages"]
        est = sum(tokens.count(e["text"]) for e in prompt["entries"])
        # Remove the synthetic test turn so the history size stays identical for the next window
        await client.delete(f"/api/messages/{msgs[-1]['id']}")
        await client.delete(f"/api/messages/{msgs[-2]['id']}")
        return len(sent_chat_msgs), dropped_msgs, est

    sent_15k, drop_15k, tok_15k = await measure(15_000)
    sent_50k, drop_50k, tok_50k = await measure(50_000)
    sent_100k, drop_100k, tok_100k = await measure(100_000)

    # Strictly monotonic: larger window -> strictly more chat messages sent & strictly fewer dropped
    assert sent_15k < sent_50k < sent_100k, f"Expected monotonic sent counts, got {sent_15k}, {sent_50k}, {sent_100k}"
    assert drop_15k > drop_50k > drop_100k, f"Expected monotonic dropped counts, got {drop_15k}, {drop_50k}, {drop_100k}"
    # Confirm Braille regex actually transformed the prompt messages sent to the model
    assert "\u2800" in fake_llm.requests[-1]["messages"][-1]["content"]
    # Every window stays within its prompt budget (window - max_tokens) and reclaims unused memory_reserve (>88% full)
    assert 12_000 <= tok_15k <= 14_000, f"15k budget utilization off: {tok_15k}"
    assert 43_000 <= tok_50k <= 49_000, f"50k budget utilization off: {tok_50k}"
    assert 87_000 <= tok_100k <= 99_000, f"100k budget utilization off: {tok_100k}"


