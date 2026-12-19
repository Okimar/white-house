"""End-to-end tests for:
1. Assistant preference/language persistence & skipping redundant clarifying questions.
2. Assistant persistent `custom_prompt` tail injection.
3. Assistant `list_chats`, `search_messages`, and `open_chat` tools (+ STT route protection).
4. Speech-to-text (STT) settings (write-only key) and `/api/stt/transcribe` proxy.
5. Built-in Prompt Enhancer plugin (current prompt only, persistent injection, untouched chat history, prompt regex preserved).
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from tavern.services import assistant, assistant_app, assistant_tools, stt


async def _wait(ctx, run_id: str) -> None:
    run = ctx.runs.get(run_id)
    assert run is not None
    await asyncio.wait([run.task], timeout=10)


async def test_assistant_custom_prompt_injected_at_end_and_language_remembered(client, ctx, fake_llm):
    await client.post("/api/connections", json={"name": "fake", "base_url": "http://llm/v1", "model": "m"})
    saved = await client.put("/api/assistant/settings", json={
        **assistant.defaults(),
        "custom_prompt": "Всегда пиши сухо и по пунктам.",
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["custom_prompt"] == "Всегда пиши сухо и по пунктам."

    # 1. Small request: verify custom_prompt is appended at the very end of the last user message
    conv = (await client.post("/api/assistant/chats")).json()
    fake_llm.queue(json.dumps({"say": "Готово.", "actions": []}))
    r = await client.post(f"/api/assistant/chats/{conv['id']}/send", json={"text": "Привет"})
    assert r.status_code == 202
    await _wait(ctx, r.json()["run_id"])
    last_user = [m for m in fake_llm.requests[-1]["messages"] if m["role"] == "user"][-1]["content"]
    assert "Всегда пиши сухо и по пунктам." in last_user

    # 2. First big task: language question is asked once and persisted when answered
    conv2 = (await client.post("/api/assistant/chats")).json()
    fake_llm.queue(
        json.dumps({"say": "Нужны детали", "actions": [], "big": True}),
        json.dumps({"say": "Пара вопросов", "questions": [
            {"text": "Какой тон?", "options": ["Мрачный", "Светлый"], "default": 0}
        ]}),
    )
    r2 = await client.post(f"/api/assistant/chats/{conv2['id']}/send", json={"text": "Сделай новый лорбук"})
    assert r2.status_code == 202
    await _wait(ctx, r2.json()["run_id"])
    d2 = (await client.get(f"/api/assistant/chats/{conv2['id']}")).json()
    assert any(q["id"] == "language" for q in d2["task"]["questions"])

    # User answers language="Русский" -> persisted in assistant memory & advances to plan
    fake_llm.queue(json.dumps({
        "say": "План", "approved": False, "goal": "Лорбук", "decisions": ["Русский"],
        "items": [{"title": "База", "detail": "Основа"}],
    }))
    ra = await client.post(f"/api/assistant/chats/{conv2['id']}/answers", json={"answers": {"q1": "Мрачный", "language": "Русский"}})
    assert ra.status_code == 202
    await _wait(ctx, ra.json()["run_id"])
    mem = (await client.get("/api/assistant/memory")).json()["memory"]
    assert any("Русский" in f["text"] and "Язык содержимого по умолчанию" in f["text"] for f in mem)

    # 3. New conversation big task: planner returns questions=[] -> skips questions card straight to plan!
    conv3 = (await client.post("/api/assistant/chats")).json()
    fake_llm.queue(
        json.dumps({"say": "Начинаю", "actions": [], "big": True}),
        json.dumps({"say": "Всё понятно", "questions": []}),
        json.dumps({
            "say": "План готов", "approved": False, "goal": "Лорбук 2", "decisions": ["Русский"],
            "items": [{"title": "Мир", "detail": "Описание"}],
        }),
    )
    r3 = await client.post(f"/api/assistant/chats/{conv3['id']}/send", json={"text": "Сделай ещё один лорбук"})
    assert r3.status_code == 202
    await _wait(ctx, r3.json()["run_id"])
    d3 = (await client.get(f"/api/assistant/chats/{conv3['id']}")).json()
    assert d3["task"]["phase"] == "plan"
    assert d3["task"]["language"] == "Русский"
    # Verify planner also received custom_prompt at tail
    assert any("Всегда пиши сухо и по пунктам." in m["content"] for m in fake_llm.requests[-1]["messages"] if m["role"] == "user")


async def test_assistant_chat_navigation_and_search_tools(client, ctx):
    ch = ctx.characters.create({"name": "Лира", "description": "Помощница"})
    c1 = ctx.chats.create_chat(character_id=ch["id"], title="Таверна у моря")
    c2 = ctx.chats.create_chat(character_id=ch["id"], title="Северный замок")
    target_msg = ctx.chats.add_message(c2["id"], role="user", content="Секретный маяк зажёгся на рассвете.", name="Элана")
    for i in range(60):
        ctx.chats.add_message(
            c2["id"], role="assistant" if i % 2 else "user",
            content=f"Обычный ход {i}", parent_id=ctx.chats.get_chat(c2["id"])["leaf_id"],
        )

    env = assistant_tools.Env(ctx, c1["id"])
    listed = (await assistant_app.list_chats(env, {"query": "замок"})).result
    assert len(listed) == 1 and listed[0]["id"] == c2["id"]

    found = (await assistant_app.search_messages(env, {"query": "маяк"})).result
    assert len(found) == 1
    assert found[0]["chat_id"] == c2["id"] and found[0]["message_id"] == target_msg["id"] and found[0]["on_path"] is True

    # Intercept assistant_ui SSE notice and respond as the open browser page would
    from tests.integration.test_assistant_ui import fake_ui_page, wait_listening

    seen_payloads = []
    page_task, ready = fake_ui_page(ctx, client, seen=seen_payloads)
    await wait_listening(ctx, page_task, ready)
    try:
        res = await asyncio.wait_for(assistant_app.open_chat(env, {"title": "Северный замок", "query": "маяк"}), timeout=3)
    finally:
        page_task.cancel()
        try:
            await page_task
        except asyncio.CancelledError:
            pass
    assert res.result["ok"] is True
    assert res.result["chat_id"] == c2["id"]
    assert res.result["message"]["message_id"] == target_msg["id"]
    assert seen_payloads[0]["action"] == "open_chat"
    assert seen_payloads[0]["payload"]["depth"] == 0
    assert seen_payloads[0]["payload"]["on_path"] is True

    # Ensure STT settings endpoint is closed to assistant app_call
    with pytest.raises(assistant_tools.ToolError, match="closed"):
        await assistant_app.app_call(env, {"method": "PUT", "path": "/stt/settings", "body": {"provider": "off"}})


async def test_stt_settings_and_transcription_proxy(client, ctx):
    captured = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = request.content
        return httpx.Response(200, json={"text": "Привет, это тестовая диктовка."})

    old = stt.transport
    stt.transport = httpx.MockTransport(handler)
    try:
        r = await client.put("/api/stt/settings", json={
            "provider": "openai",
            "url": "https://stt.example/v1",
            "model": "whisper-large-v3-turbo",
            "language": "ru",
            "api_key": "sk-stt-secret",
        })
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["has_key"] is True and "sk-stt-secret" not in json.dumps(data)

        g = (await client.get("/api/stt/settings")).json()
        assert g["provider"] == "openai" and g["has_key"] is True and "sk-stt-secret" not in json.dumps(g)

        t = await client.post(
            "/api/stt/transcribe?name=clip.webm",
            content=b"fake-audio-bytes",
            headers={"Content-Type": "audio/webm"},
        )
        assert t.status_code == 200, t.text
        assert t.json() == {"text": "Привет, это тестовая диктовка."}
        assert captured["url"] == "https://stt.example/v1/audio/transcriptions"
        assert captured["auth"] == "Bearer sk-stt-secret"
        assert b"whisper-large-v3-turbo" in captured["body"]
        assert b"fake-audio-bytes" in captured["body"]
    finally:
        stt.transport = old


async def test_enhancer_plugin_transforms_only_current_outgoing_prompt(client, ctx, fake_llm):
    ann = (await client.post("/api/characters", json={"name": "Лира", "description": "Помощница"})).json()
    conn = (await client.post("/api/connections", json={"name": "fake", "base_url": "http://llm/v1", "model": "m"})).json()
    await client.put("/api/settings", json={"active_connection": conn["id"]})
    chat = (await client.post("/api/chats", json={"character_id": ann["id"]})).json()["chat"]
    chat_id = chat["id"]

    # Add a Braille-blank prompt regex rule to prove regex still runs after enhancer rewrite
    rr = await client.post("/api/regex/rules", json={
        "name": "Braille", "find": "/ /g", "replace": "\u2800",
        "scope": "global", "when": "prompt", "places": ["user"], "enabled": True,
    })
    assert rr.status_code == 201

    # Enable enhancer plugin & grant model access
    assert (await client.post("/api/plugins/enhancer/enable", json={})).status_code == 200
    assert (await client.put("/api/plugins/enhancer/access", json={"models": True})).status_code == 200
    assert (await client.put("/api/plugins/enhancer/settings", json={
        "extra_injection": "Сохраняй лаконичный тон.",
    })).status_code == 200

    raw_draft = "привит я иду в зомок"
    improved_draft = "Привет, я иду в замок."

    # 1. Stage via prepare action -> verify lightweight model gets ONLY system+injection + current draft (no history!)
    fake_llm.queue(improved_draft)
    prep = await client.post("/api/plugins/enhancer/actions/prepare", json={"chat_id": chat_id, "text": raw_draft})
    assert prep.status_code == 200, prep.text
    assert prep.json()["result"]["improved"] == improved_draft
    enh_req = fake_llm.requests[-1]["messages"]
    assert len(enh_req) == 2
    assert enh_req[0]["role"] == "system" and "Сохраняй лаконичный тон." in enh_req[0]["content"]
    assert enh_req[1] == {"role": "user", "content": raw_draft}

    # 2. Send chat message with raw_draft -> main model sees IMPROVED + BRAILLE text, DB keeps RAW text untouched!
    fake_llm.queue("Ответ основной модели")
    send_res = await client.post(f"/api/chats/{chat_id}/send", json={"text": raw_draft})
    assert send_res.status_code == 202
    await _wait(ctx, send_res.json()["run_id"])

    main_req = fake_llm.requests[-1]["messages"]
    sent_user_text = [m["content"] for m in main_req if m["role"] == "user"][-1]
    assert sent_user_text == improved_draft.replace(" ", "\u2800")

    stored_msgs = (await client.get(f"/api/chats/{chat_id}/messages")).json()["messages"]
    stored_user = next(m for m in stored_msgs if m["role"] == "user")
    assert stored_user["content"] == raw_draft  # chat history untouched!

    # 3. Next regular turn does NOT reuse enhancer (only applied to that single outgoing prompt)
    fake_llm.queue("Второй ответ")
    send2 = await client.post(f"/api/chats/{chat_id}/send", json={"text": "Обычное сообщение"})
    await _wait(ctx, send2.json()["run_id"])
    # Earlier user message in history is still the original raw_draft (with Braille spaces), not improved_draft
    history_texts = [m["content"] for m in fake_llm.requests[-1]["messages"] if m["role"] == "user"]
    assert raw_draft.replace(" ", "\u2800") in history_texts
