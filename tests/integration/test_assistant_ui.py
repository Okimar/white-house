"""Direct no-screenshot UI control (`ui_state`, `ui_action`), built-in app knowledge,
bulk chat replacement (`replace_in_chat`), theme parity tools, and fast-path optimizations."""

from __future__ import annotations

import asyncio
import json

import pytest

from tavern.services import assistant, assistant_engine as engine, assistant_tools as tools, assistant_ui as ui
from tests.integration.test_assistant_api import ask as ask_chat
from tests.integration.test_assistant_web import J, act, ask, conversation, setup


def fake_ui_page(ctx, client, *, handler=None, seen: list | None = None):
    """Simulates web/core/assistantUi.js listening to SSE notices and posting JSON replies."""
    ready = asyncio.Event()

    async def run() -> None:
        stream = ctx.notices.subscribe()
        ready.set()
        async for event in stream:
            if event["type"] != "assistant_ui":
                continue
            if seen is not None:
                seen.append(event)
            reply = handler(event) if handler else {"ok": True, "screen": "chat", "layout": {"menu_mode": "top"}}
            if reply is not None:
                await client.post(f"/api/assistant/ui/{event['id']}", json=reply)

    task = asyncio.ensure_future(run())
    return task, ready


async def wait_listening(ctx, task, ready) -> None:
    await ready.wait()
    for _ in range(200):
        if ctx.notices.listeners:
            return
        await asyncio.sleep(0.01)
    task.cancel()
    raise AssertionError("page did not subscribe")


def test_system_prompt_has_full_app_map_and_hides_screenshot():
    described = tools.describe()
    assert "ui_state" in described and "ui_action" in described and "replace_in_chat" in described
    assert "- screenshot:" not in described
    assert "text_colors" in engine.APP_MAP
    assert "NO streaming toggle" in engine.APP_MAP
    for tab in ("main", "connections", "spending", "prompt", "lore", "look", "regex", "pictures", "plugins", "skills", "changes", "backups"):
        assert f"`{tab}`" in engine.APP_MAP
    assert engine.MINI_PLAN is False
    assert engine.MAX_ACTIONS == 16


async def test_ui_state_and_ui_action_without_screenshots(client, ctx, fake_llm):
    await setup(client)
    seen: list = []

    def handler(ev):
        if ev["action"] == "state":
            return {"ok": True, "screen": "home", "layout": {"menu_mode": "top", "menu_folded": False}}
        if ev["action"] == "open_settings":
            return {"ok": True, "did": "open_settings", "tab": ev["payload"].get("tab")}
        return {"ok": True}

    task, ready = fake_ui_page(ctx, client, handler=handler, seen=seen)
    await wait_listening(ctx, task, ready)
    conv = await conversation(client)
    fake_llm.queue(
        J(say="", actions=[act("ui_state"), act("ui_action", action="open_settings", payload={"tab": "regex"})]),
        J(say="Открыл вкладку «Регекс».", actions=[]),
    )
    state = await ask(client, ctx, conv, "Открой настройки регекса")
    task.cancel()

    assert [e["action"] for e in seen] == ["state", "open_settings"]
    assert seen[1]["payload"] == {"tab": "regex"}
    sent_second = json.dumps(fake_llm.requests[1]["messages"], ensure_ascii=False)
    assert "image_url" not in sent_second  # strictly zero screenshots
    assert "open_settings" in sent_second and "regex" in sent_second
    assert state["messages"][-1]["text"] == "Открыл вкладку «Регекс»."


async def test_ui_reply_security_and_errors(client, ctx, fake_llm):
    assert (await client.post("/api/assistant/ui/unknown-id", json={"ok": True})).status_code == 404
    with pytest.raises(ui.NoPage, match="Нет открытой страницы"):
        await ui.request(ctx, "state")
    with pytest.raises(ui.NoPage, match="Unknown UI action"):
        await ui.request(ctx, "rm_rf")

    await setup(client)
    conv = await conversation(client)
    fake_llm.queue(
        J(say="", actions=[act("app_call", method="POST", path="/assistant/ui/x", body={"ok": True})]),
        J(say="Закрыто.", actions=[]),
    )
    state = await ask(client, ctx, conv, "подделай ответ")
    assert "closed" in json.dumps(state["messages"], ensure_ascii=False).lower()


async def test_replace_in_chat_regex_and_undo(client, ctx, fake_llm):
    await setup(client)
    chat = (await client.post("/api/chats", json={"title": "Тест Брайля"})).json()["chat"]
    m1 = ctx.chats.add_message(chat["id"], role="user", content="Привет мир")
    m2 = ctx.chats.add_message(chat["id"], parent_id=m1["id"], role="assistant", content="Ответ с пробелами")

    conv = await conversation(client)
    B = "\u2800"
    fake_llm.queue(
        J(say="", actions=[act("replace_in_chat", find="/ /g", replace=B, regex=True, roles=["user"])]),
        J(say="Заменил пробелы в твоих сообщениях на Брайль.", actions=[]),
    )
    state = await ask_chat(client, ctx, conv, "Замени пробелы в моих сообщениях на Брайль", chat["id"])
    assert ctx.chats.get_message(m1["id"])["content"] == f"Привет{B}мир"
    assert ctx.chats.get_message(m2["id"])["content"] == "Ответ с пробелами"

    # Undo restores original message text cleanly
    action_id = state["actions"][0]["id"]
    undone = await client.post(f"/api/assistant/actions/{action_id}/undo")
    assert undone.status_code == 200
    assert ctx.chats.get_message(m1["id"])["content"] == "Привет мир"


async def test_theme_colors_and_delete_theme_parity(client, ctx, fake_llm):
    await setup(client)
    conv = await conversation(client)
    fake_llm.queue(
        J(say="", actions=[act("make_theme", name="Коралловая")]),
        J(say="", actions=[act("set_theme_colors", colors={"accent": "#ff85b8"})]),
        J(say="Готово.", actions=[]),
    )
    state = await ask(client, ctx, conv, "Создай тему Коралловая с акцентом #ff85b8")
    active_id = ctx.settings.get("theme")
    assert active_id and active_id != "default"
    theme_css = ctx.themes.file(active_id, "theme.css").read_text(encoding="utf-8")
    assert "#ff85b8" in theme_css
    assert len(state["actions"]) == 2
    # Undo set_theme_colors restores previous theme.css
    undo_res = await client.post(f"/api/assistant/actions/{state['actions'][1]['id']}/undo")
    assert undo_res.status_code == 200
    assert "#ff85b8" not in ctx.themes.file(active_id, "theme.css").read_text(encoding="utf-8")


async def test_big_work_inline_skill_skips_extra_choose_skill_call(client, ctx, fake_llm):
    await setup(client)
    await client.post("/api/skills", json={"name": "characters", "title": "Персонажи", "description": "cards", "body": "Write cards."})
    conv = await conversation(client)
    fake_llm.queue(
        J(say="", actions=[], big=True, no_questions=True, skill="characters"),
        J(say="План:", goal="Карточка", decisions=["язык русский"],
          items=[{"title": "Создать карточку", "detail": "Элана"}]),
    )
    state = await ask(client, ctx, conv, "Создай персонажа Элана без вопросов")
    # Only 2 LLM calls total (small router + plan), NOT 3 (choose_skill was skipped!)
    assert len(fake_llm.requests) == 2
    assert state["task"]["skill"] == "characters"
    assert state["task"]["phase"] == "plan"


async def test_assistant_sanitizes_high_rp_sampling_params(client, ctx):
    conn = (await client.post("/api/connections", json={
        "name": "RP",
        "base_url": "http://llm/v1",
        "model": "fake-model",
        "params": {"temperature": 1.2, "frequency_penalty": 0.4, "presence_penalty": 0.3, "max_context_tokens": 64000},
    })).json()
    await client.put("/api/settings", json={"active_connection": conn["id"]})
    _, _, params = assistant.target(ctx, "", None)
    assert params.get("temperature") == 0.4
    assert "frequency_penalty" not in params
    assert "presence_penalty" not in params
    assert "max_context_tokens" not in params
