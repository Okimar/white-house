"""Integration tests for Memory++ v2: lorebook budget clamp, always-on index + active recall,
last_inject diagnostics, mentioned members in layers, free-form threads lifecycle, faces exclusion fix,
per-chat model overrides, Settings summary overview, and export/import preservation."""

from __future__ import annotations

import asyncio
import json

from tests.integration.test_memory_chapters import chapter_chat, rerun, view
from tests.integration.test_memory_layers import layers_answer
from tests.integration.test_memory_plugin import boot, idle, memory_module, say, send, state_of, switch
from tests.integration.test_memory_summaries import STORY, answer, models_on, plugin_module
from tests.integration.test_memory_threads import item, rows, threads_answer


async def test_200k_window_with_heavy_lorebooks_keeps_full_history(client, ctx, fake_llm):
    setup = await boot(client, ctx, window=200_000)
    chat_id = setup["chat"]["id"]
    book = (await client.post("/api/lorebooks", json={"name": "Большой лор"})).json()["id"]
    # Always-active big lore entries + preset huge lore_pct=80% should still clamp and keep history
    for i in range(6):
        await client.post(f"/api/lorebooks/{book}/blocks", json={
            "title": f"Энциклопедия {i}",
            "content": f"Лор текст {i} " + ("описание мира " * 120),
            "mode": "constant",
        })
    await client.put("/api/lorebook-uses", json={"scope": "chat", "target": chat_id, "lorebook_ids": [book]})
    for i in range(18):
        say(ctx, chat_id, "user" if i % 2 == 0 else "assistant", f"История шага {i}: важное событие.")
    events = await send(client, ctx, chat_id, "продолжаем")
    assert events[-1]["type"] == "done"
    prompt = json.dumps(fake_llm.requests[-1]["messages"], ensure_ascii=False)
    for i in range(18):
        assert f"История шага {i}" in prompt


async def test_always_on_index_active_recall_and_last_inject_diagnostics(client, ctx, fake_llm):
    setup, chat_id, ids = await chapter_chat(client, ctx, fake_llm, 20, {12: "*** Глава"}, run=False, window=150_000)
    await models_on(client, summaries=True, recall=True, recall_mode="always")
    # Summary creation during idle
    fake_llm.queue(json.dumps({
        "title": "Сделка у пристани",
        "gist": "Анна узнала код от сейфа: 4791.",
        "summary": "Анна долго говорила с капитаном у пристани. Тот назвал точный код.",
    }, ensure_ascii=False))
    ctx.chats.set_content(ids[3], "Капитан прошептал: код от старого сейфа 4791, не забудь его.")
    await switch(client, chat_id)
    await idle(ctx, chat_id)
    memory_module().WAKE_DELAY = 60

    # Active recall JSON call (pulls verbatim messages 3..5) followed by chat completion reply
    fake_llm.queue(
        json.dumps({"chapters": [{"id": "C1", "mode": "messages", "from_no": 3, "to_no": 5}], "faces": [], "threads": []}),
        "Код 4791, Анна!",
    )
    events = await send(client, ctx, chat_id, "Напомни, какой был код?")
    assert events[-1]["type"] == "done"

    chat_req_text = json.dumps(fake_llm.requests[-1]["messages"], ensure_ascii=False)
    assert "[Оглавление истории" in chat_req_text
    assert "4791" in chat_req_text
    assert "[СПРАВКА ПАМЯТИ" in chat_req_text
    assert "Глава 1, точные сообщения №3–№5" in chat_req_text

    st = await state_of(client, chat_id)
    diag = st["last_inject"]
    assert diag is not None
    assert diag["recall_used"] is True
    assert diag["recall_error"] == ""
    assert diag["history_total"] >= 20 and diag["history_sent"] >= 20
    sources = [m["source"] for m in diag["memory_entries"]]
    assert "plugin:memory:index" in sources
    assert any(s.startswith("plugin:memory:recall:") for s in sources)

    # Recall failure never blocks chat generation
    fake_llm.fail_next(500, "recall down")
    events2 = await send(client, ctx, chat_id, "И что дальше?")
    assert events2[-1]["type"] == "done"
    diag2 = (await state_of(client, chat_id))["last_inject"]
    assert diag2["recall_error"] != ""


async def test_layers_include_mentioned_member_and_refresh_clears_failed_runs(client, ctx, fake_llm):
    setup, chat_id, _ = await chapter_chat(client, ctx, fake_llm, 20, {12: "*** Глава"}, run=False)
    ann, bob = setup["ann"], setup["bob"]
    await client.put(f"/api/characters/{ann['id']}", json={"name": "Ann", "description": "Innkeeper"})
    await client.put(f"/api/characters/{bob['id']}", json={"name": "Bob", "description": "Blacksmith"})
    await client.post(f"/api/chats/{chat_id}/members", json={"character_id": ann["id"]})
    await client.post(f"/api/chats/{chat_id}/members", json={"character_id": bob["id"]})
    plugin_module("store").set_member(ctx.db, chat_id, "user", no_layer=True)
    await models_on(client, summaries=True, development=True)

    # Chapter mentions Bob even though Bob never authored a message; fail layer generation first, then refresh
    fake_llm.queue(
        answer("Таверна", "Анна передала кузнецу Bob мешок монет и попросила выковать ключ."),
    )
    fake_llm.fail_next(500, "bad input")
    await switch(client, chat_id)
    await idle(ctx, chat_id)

    lv = await view(client, chat_id, "layers")
    assert len(lv["runs_failed"]) == 1 and lv["runs_failed"][0]["error"]

    fake_llm.queue(layers_answer(("Bob", "Bob получил монеты и готовит ключ.")))
    await view(client, chat_id, "layers_refresh", all=False)
    await idle(ctx, chat_id)
    lv2 = await view(client, chat_id, "layers")
    assert lv2["runs_failed"] == []
    bob_layer = next(m for m in lv2["members"] if m["target"] == bob["id"])
    assert bob_layer["text"] == "Bob получил монеты и готовит ключ."


async def test_threads_freeform_pinned_separate_lock_status_and_threads_check(client, ctx, fake_llm):
    setup, chat_id, ids = await chapter_chat(client, ctx, fake_llm, 20, {12: "*** Глава"}, run=False)
    ann = setup["ann"]
    await client.put(f"/api/characters/{ann['id']}", json={"name": "Ann", "description": "Innkeeper"})
    await client.post(f"/api/chats/{chat_id}/members", json={"character_id": ann["id"]})
    ctx.chats.set_content(ids[2], "Торговец сказал: я продам тебе карту за пятьдесят золотых.")
    ctx.chats.set_content(ids[4], "Анна поклялась: я всегда защищаю путников.")
    await models_on(client, threads=True, recall=False)

    fake_llm.queue(threads_answer(new=[
        {"kind": "сделка", "pinned": False, "who": "User", "to": "Ann",
         "quote": "я продам тебе карту за пятьдесят золотых", "message_no": 3, "importance": 2, "knows": []},
        {"kind": "принцип чести", "pinned": True, "who": "Ann", "to": "",
         "quote": "я всегда защищаю путников", "message_no": 5, "importance": 3, "knows": []},
    ]))
    await switch(client, chat_id)
    await idle(ctx, chat_id)

    all_rows = rows(ctx, chat_id)
    assert len(all_rows) == 2
    deal = next(r for r in all_rows if r["kind"] == "сделка")
    vow = next(r for r in all_rows if r["kind"] == "принцип чести")

    # Hand-editing wording locks wording ONLY (`locked=1`), NOT `lock_status`
    await view(client, chat_id, "thread_edit", thread_id=deal["id"], quote="я продам тебе карту за пятьдесят золотых!")
    tv = await view(client, chat_id, "threads")
    deal_item = item(tv, "я продам тебе карту за пятьдесят золотых!")
    assert deal_item["locked"] is True and deal_item["lock_status"] is False

    # `pinned=True` appears after Ann's card automatically
    memory_module().WAKE_DELAY = 60
    r = await client.post(f"/api/chats/{chat_id}/send", json={"text": "Привет, Анна"})
    await asyncio.wait([ctx.runs.get(r.json()["run_id"]).task], timeout=10)
    prompt = json.dumps(fake_llm.requests[-1]["messages"], ensure_ascii=False)
    assert "я всегда защищаю путников" in prompt

    # Manual `threads_check` still updates status on hand-edited thread because `lock_status=False`
    say(ctx, chat_id, "user", "Вот пятьдесят золотых, сделка выполнена, забираю карту.")
    fake_llm.queue(threads_answer(changes=[{"id": "T1", "status": "kept", "note": "золото отдано"}]))
    checked = await view(client, chat_id, "threads_check")
    assert checked["checked"]["changed"] >= 1
    assert item(checked, "я продам тебе карту за пятьдесят золотых!")["status"] == "kept"

    # Closed `kept` thread leaves the prompt
    r2 = await client.post(f"/api/chats/{chat_id}/send", json={"text": "вспомним золотых карта"})
    await asyncio.wait([ctx.runs.get(r2.json()["run_id"]).task], timeout=10)
    saw2 = (await client.get(f"/api/messages/{ctx.chats.get_chat(chat_id)['leaf_id']}/prompt")).json()
    mem_only = " ".join(e["text"] for e in saw2["entries"] if str(e.get("source") or "").startswith("plugin:memory:"))
    assert "пятьдесят золотых" not in mem_only


async def test_faces_not_excluded_by_lorebook_titles_and_faces_refresh(client, ctx, fake_llm):
    setup, chat_id, ids = await chapter_chat(client, ctx, fake_llm, 20, {12: "*** Глава"}, run=False)
    ann = setup["ann"]
    await client.post(f"/api/chats/{chat_id}/members", json={"character_id": ann["id"]})
    # Make Ганс recur across >= 2 messages inside the closed chapter so recurs() triggers!
    ctx.chats.set_content(ids[1], "Трактирщик Ганс протёр стойку.")
    ctx.chats.set_content(ids[3], "Ганс налил две кружки эля.")
    # Create a lorebook bubble named "Ганс" — must NOT block extracting side character "Ганс"!
    book = (await client.post("/api/lorebooks", json={"name": "Город"})).json()["id"]
    await client.post(f"/api/lorebooks/{book}/blocks", json={"title": "Ганс", "content": "Запись в лоре."})
    await client.put("/api/lorebook-uses", json={"scope": "chat", "target": chat_id, "lorebook_ids": [book]})
    await models_on(client, faces=True)

    fake_llm.queue(json.dumps({"faces": [{"face": "", "name": "Ганс", "aliases": ["Трактирщик Ганс"],
                                          "card": "Ганс держит старую таверну на краю площади."}]}, ensure_ascii=False))
    await switch(client, chat_id)
    await idle(ctx, chat_id)
    fv = await view(client, chat_id, "faces")
    assert [f["name"] for f in fv["faces"]] == ["Ганс"]


async def test_per_chat_model_override_and_settings_chats_overview_and_export(client, ctx, fake_llm):
    setup, chat_id, _ = await chapter_chat(client, ctx, fake_llm, 20, {12: "*** Глава"}, run=False)
    c2 = (await client.post("/api/connections", json={"name": "Cheap", "base_url": "http://llm/v1", "model": "mini-v2"})).json()
    await models_on(client, summaries=True, threads=True)

    # Set custom provider + model for chat_id ONLY
    res = await view(client, chat_id, "chat_model_set", connection_id=c2["id"], model="custom-mem-9")
    assert res["connection_id"] == c2["id"] and res["model"] == "custom-mem-9"
    assert res["resolved_connection_id"] == c2["id"] and res["resolved_model"] == "custom-mem-9"

    fake_llm.queue(
        json.dumps({"title": "Первая", "gist": "Короткая сводка.", "summary": STORY}, ensure_ascii=False),
        threads_answer(new=[{"kind": "клятва", "pinned": True, "who": "User", "to": "",
                             "quote": "Я заказываю эль номер 0", "message_no": 1, "importance": 3}]),
    )
    await switch(client, chat_id)
    await idle(ctx, chat_id)

    mem_reqs = [r for r in fake_llm.requests if r.get("model") == "custom-mem-9"]
    assert len(mem_reqs) >= 1

    overview = (await client.post("/api/plugins/memory/actions/chats_overview", json={})).json()["result"]["chats"]
    entry = next(c for c in overview if c["chat_id"] == chat_id)
    assert entry["enabled"] is True and entry["chapters"] == 1 and entry["summarized"] == 1
    assert entry["threads"] == 1 and entry["memory_model_name"] == "custom-mem-9"

    # Export / Import preserves gist + pinned + lock_status
    chap_id = (await view(client, chat_id))["chapters"][0]["id"]
    await view(client, chat_id, "edit", chapter_id=chap_id, gist="Исправленный индекс.")
    exported = (await client.get(f"/api/chats/{chat_id}/export.jsonl")).text
    assert "Исправленный индекс." in exported
    imported = await client.post("/api/chats/import.jsonl", content=exported.encode())
    assert imported.status_code == 201, imported.text
    imported_id = imported.json()["chat"]["id"]
    iv = await view(client, imported_id)
    assert iv["chapters"][0]["gist"] == "Исправленный индекс."
    tv = await view(client, imported_id, "threads")
    assert item(tv, "Я заказываю эль номер 0")["pinned"] is True


async def test_resummarize_all_bulk_reset_and_versions_count(client, ctx, fake_llm):
    """`resummarize`, `resummarize_all`, `bulk_start` reset failed chapters & expose `queued` + `versions_count`."""
    from tavern.builtin_plugins.memory import store as mem_store

    _, chat_id, _ = await chapter_chat(client, ctx, fake_llm, 24, {8: "*** Глава 2", 16: "*** Глава 3"}, run=True)
    await models_on(client, summaries=True, threads=True, recall=False)
    memory_module().WAKE_DELAY = 60

    v0 = await view(client, chat_id)
    assert len(v0["chapters"]) >= 2
    c1, c2 = v0["chapters"][0], v0["chapters"][1]
    assert c1["versions_count"] == 0

    # Simulate a chapter stuck in failed with tries=22 (like old v1 overflow)
    rows_db = mem_store.chapter_rows(ctx.db, chat_id)
    r1 = next(r for r in rows_db if r["id"] == c1["id"])
    mem_store.put_chapters(ctx.db, [{**r1, "state": "failed", "tries": 22, "error": "Provider returned 400: prompt is too long"}])

    # Single resummarize resets tries/error and marks queued=True
    r_one = await view(client, chat_id, "resummarize", chapter_id=c1["id"])
    assert r_one["queued"] == 1
    c1_after = next(c for c in r_one["chapters"] if c["id"] == c1["id"])
    assert c1_after["queued"] is True and c1_after["tries"] == 0 and c1_after["error"] == "" and c1_after["state"] == "raw"

    # Hand-edit c2 twice -> versions_count becomes 2 and c2 is locked
    await view(client, chat_id, "summary_edit", chapter_id=c2["id"], text="Первый ручной пересказ главы два для теста.")
    v1 = await view(client, chat_id)
    assert next(c for c in v1["chapters"] if c["id"] == c2["id"])["versions_count"] == 1
    await view(client, chat_id, "summary_edit", chapter_id=c2["id"], text="Второй ручной пересказ главы два для теста.")
    v2 = await view(client, chat_id)
    c2_after = next(c for c in v2["chapters"] if c["id"] == c2["id"])
    assert c2_after["versions_count"] == 2 and c2_after["locked"] is True

    # resummarize_all skips locked c2 and queues unlocked chapters
    r_all = await view(client, chat_id, "resummarize_all")
    assert r_all["queued"] == len([c for c in v2["chapters"] if c["state"] != "deleted" and not c["locked"]])
    assert next(c for c in r_all["chapters"] if c["id"] == c2["id"])["queued"] is False

    # bulk_start resets failed chapters + failed thread runs and returns on=True
    mem_store.put_chapters(ctx.db, [{**r1, "state": "failed", "tries": 22, "error": "400 overflow"}])
    mem_store.put_run(ctx.db, mem_store.THREAD_RUNS, chat_id, c1["id"], "failed", "400 overflow")
    started = await view(client, chat_id, "bulk_start", confirmed=True)
    assert started["on"] is True
    assert isinstance(started["steps"], list)
    r1_reset = next(r for r in mem_store.chapter_rows(ctx.db, chat_id) if r["id"] == c1["id"])
    assert r1_reset["state"] == "raw" and r1_reset["tries"] == 0
    assert c1["id"] not in mem_store.runs(ctx.db, mem_store.THREAD_RUNS, chat_id)

    # bulk_stop clears `force` queue immediately so chapters no longer show `queued=True`
    stopped = await view(client, chat_id, "bulk_stop")
    assert stopped["stopped"] is True and stopped["on"] is False and stopped["queued_count"] == 0
    v_after_stop = await view(client, chat_id)
    assert all(not c["queued"] for c in v_after_stop["chapters"])

    # Logs actions: entries recorded, exportable as plain text, and clearable
    logs_res = await view(client, chat_id, "logs")
    assert len(logs_res["entries"]) >= 1
    assert logs_res["log_path"].endswith("memory.log")
    exp = await view(client, chat_id, "logs_export")
    assert "Memory++ v2 Diagnostic Report" in exp["text"] and chat_id in exp["text"]
    cleared = await view(client, chat_id, "logs_clear")
    assert cleared["cleared"] >= 1


async def test_saved_chunks_and_3level_autonomous_recall_drilldown(client, ctx, fake_llm):
    """Chapters persist their chunks (`p_memory_chunks`) and Active Recall autonomously drills down:
    `read_chapter` -> `read_chunks` -> `read_messages` -> injects verbatim messages & records `recall_trace`."""
    from tavern.builtin_plugins.memory import store as mem_store

    _, chat_id, ids = await chapter_chat(client, ctx, fake_llm, 18, {12: "*** Глава 2"}, run=True)
    ctx.chats.set_content(ids[5], "Тайный пароль от двери подвала: семь белых лилий.")
    await models_on(client, summaries=True, recall=True, recall_mode="smart")

    # Save 2 chunks for Chapter 1 directly via store (same shape summaries.summarize produces)
    v0 = await view(client, chat_id)
    chap1 = v0["chapters"][0]
    mem_store.put_summary(ctx.db, chat_id, chap1["id"], "Герои нашли тайный вход в архиве.", "h1", by="auto")
    mem_store.replace_chunks(ctx.db, chat_id, chap1["id"], [
        {"idx": 1, "first_id": ids[0], "last_id": ids[3], "first_no": 1, "last_no": 4, "msg_count": 4,
         "text": "Встреча в башне и осмотр обсидианового зала."},
        {"idx": 2, "first_id": ids[4], "last_id": ids[7], "first_no": 5, "last_no": 8, "msg_count": 4,
         "text": "Упомянут тайный пароль от двери подвала."},
    ])
    v1 = await view(client, chat_id)
    assert len(v1["chapters"][0]["chunks"]) == 2
    assert v1["chapters"][0]["chunks"][1]["first_no"] == 5 and v1["chapters"][0]["chunks"][1]["last_no"] == 8

    # Simulate autonomous 3-level drill-down during chat reply:
    # Step 1: read_chapter -> Step 2: read_chunks -> Step 3: read_messages -> Step 4: done=True -> Reply
    memory_module().WAKE_DELAY = 60
    fake_llm.queue(json.dumps({"done": False, "calls": [{"tool": "read_chapter", "chapter": "C1"}]}))
    fake_llm.queue(json.dumps({"done": False, "calls": [{"tool": "read_chunks", "chapter": "C1", "chunks": [2]}]}))
    fake_llm.queue(json.dumps({"done": False, "calls": [{"tool": "read_messages", "from_no": 5, "to_no": 7}]}))
    fake_llm.queue(json.dumps({"done": True, "chapters": [{"id": "C1", "mode": "messages", "from_no": 5, "to_no": 7}],
                               "faces": [], "threads": []}))
    fake_llm.queue("Пароль — семь белых лилий.")

    r = await client.post(f"/api/chats/{chat_id}/send", json={"text": "Какой был пароль от подвала?"})
    assert r.status_code == 202, r.text
    await asyncio.wait([ctx.runs.get(r.json()["run_id"]).task], timeout=10)

    final_prompt = json.dumps(fake_llm.requests[-1]["messages"], ensure_ascii=False)
    assert "семь белых лилий" in final_prompt
    st = await view(client, chat_id, "state")
    trace = st["last_inject"]["recall_trace"]
    assert any("read_chapter" in t for t in trace)
    assert any("read_chunks" in t for t in trace)
    assert any("read_messages" in t for t in trace)
    # Recalled block lands at depth=1 (right before the latest user message, KV-cache safe)
    sent_msgs = fake_llm.requests[-1]["messages"]
    assert "СПРАВКА ПАМЯТИ" in sent_msgs[-2]["content"]
    assert "Какой был пароль от подвала?" in sent_msgs[-1]["content"]

    # Smart filter skips LLM recall on plain scene continuation without memory cues (0 recall calls)
    before_reqs = len(fake_llm.requests)
    fake_llm.queue("Она молча кивнула и налила чай.")
    r2 = await client.post(f"/api/chats/{chat_id}/send", json={"text": "Она улыбнулась и села рядом."})
    assert r2.status_code == 202, r2.text
    await asyncio.wait([ctx.runs.get(r2.json()["run_id"]).task], timeout=10)
    assert len(fake_llm.requests) == before_reqs + 1  # only the main reply, 0 recall calls (reused cache or skipped)

    # Dry-run `recall_test` with `search_memory` + `brief` does not add any chat messages
    msg_count_before = len(ctx.chats.active_path(chat_id))
    fake_llm.queue(json.dumps({"done": False, "calls": [{"tool": "search_memory", "query": "подвал"}]}))
    fake_llm.queue(json.dumps({"done": True, "brief": "• Пароль от подвала — семь белых лилий (№6).", "chapters": [], "faces": [], "threads": []}))
    tested = await view(client, chat_id, "recall_test", query="Что там было про подвал?")
    assert tested["triggered"] is True
    assert any("search_memory" in t for t in tested["trace"])
    assert "семь белых лилий" in tested["brief"]
    assert len(ctx.chats.active_path(chat_id)) == msg_count_before


async def test_layers_refresh_all_clears_unlocked_auto_and_preserves_locked(client, ctx, fake_llm):
    """`layers_refresh(all=True)` clears unlocked auto layers for a clean rebuild while keeping locked/manual ones."""
    from tests.integration.test_memory_layers import layer_chat, layers_view

    setup, chat_id, ids = await layer_chat(client, ctx, fake_llm, persona=True)
    await switch(client, chat_id)
    ann_id = setup["ann"]["id"]
    store = plugin_module("store")
    # Seed an unlocked auto layer for Ann and a locked manual layer for user
    store.put_anchored(ctx.db, chat_id, "development", ann_id, "Старый мусорный слой Анны.", ids[5],
                       by="auto", locked=False)
    store.put_anchored(ctx.db, chat_id, "development", "user", "Ручной слой игрока под замком.", ids[5],
                       by="hand", locked=True)

    res = await view(client, chat_id, "layers_refresh", all=True)
    assert "members" in res
    after = await layers_view(client, chat_id)
    by_target = {m["target"]: m for m in after["members"]}
    assert by_target[ann_id]["text"] == ""
    assert by_target["user"]["text"] == "Ручной слой игрока под замком."
    assert by_target["user"]["locked"] is True





