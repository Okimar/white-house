"""🧠 Память++ v2. Everything is off until the plugin is switched on AND the chat's memory is enabled.

Registers: chat events that wake the chat's background job (`work.py`), `chat.created`, `meaning.wanted`,
`chat.before_generate` (`inject.py` + `recall.py`), `prompt.built` (`inject.record_hits` + live diagnostics),
and the web/assistant actions (chapters, summaries, plot, development layers + «Сейчас:», threads with
free-form types and status lifecycle, faces, per-chat model selection, and Settings summary overview).
"""

from __future__ import annotations

import asyncio
from typing import Any

from tavern.core.background import JobGaveUp
from tavern.errors import AppError
from tavern.services import cast

from . import actions, bulk, catalog, chapters, diaglog, faces, inject, layers, pieces, recall, store, threads, transfer, work

WAKE_DELAY = 2.0
RATE_RETRY = 120.0
RESUME_DELAY = 5.0
WAKE_EVENTS = ("message.received", "message.added", "message.edited", "message.excluded", "message.deleted",
               "message.swipe_selected", "chat.branch_selected")


def setup(api: Any) -> None:
    db = api.ctx.db
    cache = store.VectorCache()
    pending: dict[str, Any] = {}  # reply id -> offer metadata + diagnostics (inject.record_hits)
    timers: dict[str, asyncio.TimerHandle] = {}

    def reg(name: str, fn: Any) -> None:
        """api.action with what the assistant is told (catalog.py): describe, reads, confirm."""
        describe, reads, confirm = catalog.ACTIONS.get(name, ("", False, ""))
        api.action(name, fn, describe=describe, reads=reads, confirm=confirm)

    def stop_timers() -> None:
        for handle in timers.values():
            handle.cancel()
        timers.clear()

    api.on_unload(cache.clear)
    api.on_unload(inject.clear_prefix_cache)
    api.on_unload(recall.invalidate_all)
    api.on_unload(stop_timers)

    def wake(chat_id: str | None, delay: float | None = None) -> None:
        """Start or re-run the chat's job. Nothing at all while the chat's memory is off."""
        if not chat_id or not store.is_enabled(db, chat_id):
            return

        async def job(ctx: Any) -> None:
            try:
                retry = await work.run(api, chat_id, ctx, cache)
            except JobGaveUp:
                if bulk.is_on(api, chat_id):
                    later(chat_id, RATE_RETRY)
                raise
            if retry is not None:
                later(chat_id, retry)

        api.job(f"chat:{chat_id}", job, delay=WAKE_DELAY if delay is None else delay)

    def later(chat_id: str, seconds: float) -> None:
        old = timers.pop(chat_id, None)
        if old is not None:
            old.cancel()

        def fire() -> None:
            timers.pop(chat_id, None)
            wake(chat_id, 0.1)

        timers[chat_id] = asyncio.get_running_loop().call_later(max(1.0, seconds), fire)

    def on_event(**payload: Any) -> None:
        chat_id = payload.get("chat_id") or (payload.get("chat") or {}).get("id")
        wake(chat_id)

    for event in WAKE_EVENTS:
        api.on(event, on_event)

    def on_created(chat_id: str, **_: Any) -> None:
        if api.settings.get("new_chats"):
            store.set_enabled(db, chat_id, True)
            wake(chat_id)

    api.on("chat.created", on_created)

    def on_deleted(chat_id: str = "", message: dict[str, Any] | None = None, children: list[str] | None = None,
                   **_: Any) -> None:
        if chat_id and message and store.is_enabled(db, chat_id):
            chapters.on_message_deleted(db, chat_id, message, children or [], lambda mid: _parent(mid))
            api.notify("chapters", chat_id=chat_id)

    def _parent(message_id: str) -> str | None:
        try:
            return api.ctx.chats.get_message(message_id)["parent_id"]
        except Exception:  # noqa: BLE001
            return None

    api.on("message.deleted", on_deleted, priority=10)
    api.on("meaning.wanted", lambda value=False, chat=None, **_: inject.wants_meaning(api, value, chat))

    async def before_generate(job: Any) -> None:
        await inject.contribute(api, cache, job, pending)

    api.on("chat.before_generate", before_generate, priority=50)

    def built(messages: Any, job: Any = None, **_: Any) -> Any:
        if job is not None and pending:
            inject.record_hits(api, job, pending)
        return messages

    api.on("prompt.built", built)

    def on_cache_reset(connection_id: str = "", **_: Any) -> None:
        inject.clear_prefix_cache(connection_id or None)
        recall.invalidate_all()

    api.on("cache.reset", on_cache_reset)

    def _chat_id(payload: dict[str, Any]) -> str:
        chat_id = payload.get("chat_id")
        if not isinstance(chat_id, str) or not chat_id:
            raise AppError("Нужен chat_id", code="bad_request")
        api.ctx.chats.get_chat(chat_id)
        return chat_id

    def _text(payload: dict[str, Any], key: str) -> str:
        value = payload.get(key)
        if not isinstance(value, str) or not value:
            raise AppError(f"Нужен {key}", code="bad_request")
        return value

    def _models_allowed() -> bool:
        return work.models_allowed(api)

    def _model_warning(chat_id: str) -> str:
        if not _models_allowed():
            return ("Дополнению «Память++» не разрешено обращаться к моделям. "
                    "Включите «Модели» в Настройки → Дополнения → Память++.")
        conn_id, _ = work.resolve_model_target(api, chat_id)
        try:
            api._connection(conn_id, chat_id)
        except AppError:
            return ("Нет подключения к модели для памяти. "
                    "Выберите модель в окне «Память» или в Настройки → Подключения.")
        return ""

    def _chat_model_info(chat_id: str) -> dict[str, Any]:
        cs = store.chat_settings(db, chat_id)
        resolved_conn, resolved_model = work.resolve_model_target(api, chat_id)
        return {
            "chat_id": chat_id,
            "connection_id": str(cs.get("memory_connection") or ""),
            "model": str(cs.get("memory_model_name") or ""),
            "global_connection_id": str(api.settings.get("memory_connection") or ""),
            "global_model": str(api.settings.get("memory_model_name") or ""),
            "resolved_connection_id": resolved_conn,
            "resolved_model": resolved_model,
        }

    def state(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = _chat_id(payload)
        model = api.vectors_model()
        path = api.ctx.chats.active_path(chat_id)
        active_ids = {m["id"] for m in path}
        latest = pieces.latest_ids(path)
        all_rows = store.pieces(db, chat_id)
        eligible_rows = [p for p in all_rows if p["message_id"] in active_ids and p["message_id"] not in latest]
        tail_rows = [p for p in all_rows if p["message_id"] in latest]
        have = store.current_vector_ids(db, chat_id, model) if model else {}
        cm = _chat_model_info(chat_id)
        return {
            "enabled": store.is_enabled(db, chat_id),
            "connected": bool(model),
            "pieces": len(eligible_rows),
            "vectors": sum(1 for p in eligible_rows if have.get(p["id"]) == p["hash"]),
            "tail_pieces": len(tail_rows),
            "job": api.job_status(f"chat:{chat_id}"),
            "new_chats": bool(api.settings.get("new_chats")),
            "chapters": sum(1 for c in store.chapter_rows(db, chat_id) if c["state"] != "deleted"),
            "last_inject": store.get_last_inject(db, chat_id),
            "chat_model": {"connection_id": cm["connection_id"], "model": cm["model"]},
            "global_model": {"connection_id": cm["global_connection_id"], "model": cm["global_model"]},
            "models_allowed": _models_allowed(),
            "activity": diaglog.get_activity(chat_id),
            "queued_count": len(api.storage(chat_id).get("force", []) or []),
        }

    def view(payload: dict[str, Any]) -> dict[str, Any]:
        """The chapters of the open branch for the window and the dividers, plus the part without chapters."""
        chat_id = _chat_id(payload)
        path = api.ctx.chats.active_path(chat_id)
        chapters.refresh(db, chat_id, path)
        rows = chapters.placed(store.chapter_rows(db, chat_id), path)
        sums = store.current_summaries(db, chat_id)
        chunks_map = store.chunks_by_chapter(db, chat_id)
        forced = set(api.storage(chat_id).get("force", []))
        activity = diaglog.get_activity(chat_id)
        active_id = str(activity.get("chapter_id") or "") if activity else ""
        ver_counts = {
            r["target"]: int(r["n"])
            for r in db.fetchall(
                "SELECT target, COUNT(*) AS n FROM p_memory_texts WHERE chat_id = ? AND kind = 'summary' GROUP BY target",
                (chat_id,),
            )
        }
        out, number, q_pos = [], 0, 0
        for p in rows:
            span = chapters.eligible_in(path, p.lo, p.hi)
            if p.row["state"] != "deleted":
                number += 1
            first = span[0] if span else path[p.lo]
            is_active = bool(active_id and p.row["id"] == active_id)
            is_queued = p.row["id"] in forced and not is_active
            if is_queued:
                q_pos += 1
            out.append({
                "id": p.row["id"],
                "number": number if p.row["state"] != "deleted" else None,
                "first_id": p.row["first_id"],
                "last_id": p.row["last_id"],
                "first_no": chapters.number_of(path[p.lo]),
                "last_no": chapters.number_of(path[p.hi]),
                "count": len(span),
                "state": p.row["state"],
                "title": p.row["title"],
                "gist": p.row.get("gist") or "",
                "reason": p.row["reason"],
                "by": p.row["border_by"],
                "whole": p.row["whole"],
                "preview": recall.plain_preview(first.get("content") or "", 110),
                "summary": (sums.get(p.row["id"]) or {}).get("text", ""),
                "summary_by": (sums.get(p.row["id"]) or {}).get("by", ""),
                "locked": bool((sums.get(p.row["id"]) or {}).get("locked")),
                "error": p.row.get("error") or "",
                "tries": p.row.get("tries") or 0,
                "active": is_active,
                "queued": is_queued,
                "queue_pos": q_pos if is_queued else 0,
                "versions_count": ver_counts.get(p.row["id"], 0),
                "chunks": chunks_map.get(p.row["id"], []),
            })
        open_part = [m for m in path[chapters.open_start(rows):] if pieces.eligible(m)]
        return {
            "chapters": out,
            "open": {"count": len(open_part), "first_id": open_part[0]["id"] if open_part else ""},
            "size": int(api.settings["chapter_size"]),
            "undo": chapters.undo_label(api.storage(chat_id)),
            "enabled": store.is_enabled(db, chat_id),
            "job": api.job_status(f"chat:{chat_id}"),
            "activity": activity,
            "plot": plot_view(chat_id, path),
            "summaries_on": bool(api.settings.get("summaries")),
            "plot_on": bool(api.settings.get("plot")),
            "members": members_of(chat_id),
        }

    def plot_view(chat_id: str, path: list[dict[str, Any]]) -> dict[str, Any] | None:
        path_ids = {m["id"] for m in path}
        plot = store.plot_for_path(db, chat_id, path_ids)
        if plot is None:
            return None
        return {
            "id": plot["id"], "text": plot["text"], "locked": plot["locked"], "by": plot["by"],
            "versions_count": len(store.plot_versions(db, chat_id, path_ids)),
        }

    def members_of(chat_id: str) -> list[dict[str, Any]]:
        flags = store.member_flags(db, chat_id)
        out = []
        for m in api.ctx.members.list(chat_id):
            if m.get("is_me"):
                continue
            mine = flags.get(m["character_id"], {})
            out.append({"character_id": m["character_id"], "name": m["name"],
                        "remembers_all": bool(mine.get("remembers_all")), "no_layer": bool(mine.get("no_layer"))})
        return out

    def hand(op: Any) -> Any:
        def run(payload: dict[str, Any]) -> dict[str, Any]:
            chat_id = _chat_id(payload)
            if not store.is_enabled(db, chat_id):
                raise AppError("Память в этом чате выключена", code="memory_off")
            path = api.ctx.chats.active_path(chat_id)
            chapters.refresh(db, chat_id, path)
            me = cast.me(api.ctx, chat_id)
            op(chat_id, path, payload, api.storage(chat_id), me["character_id"] if me else "")
            recall.invalidate(chat_id)
            api.notify("chapters", chat_id=chat_id)
            return view(payload)
        return run

    def set_enabled(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = _chat_id(payload)
        store.set_enabled(db, chat_id, bool(payload.get("enabled")))
        if payload.get("enabled"):
            wake(chat_id, delay=0.2)
        else:
            api.ctx.jobs.cancel(api.id, f"chat:{chat_id}")
        return state(payload)

    def vectorize(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = _chat_id(payload)
        wake(chat_id, delay=0.2)
        return state(payload)

    def _message(payload: dict[str, Any], path: list[dict[str, Any]]) -> str:
        if isinstance(payload.get("message_id"), str) and payload["message_id"]:
            return payload["message_id"]
        number = payload.get("number")
        found = next((m["id"] for m in path if isinstance(number, int) and m["depth"] + 1 == number), None)
        if found is None:
            raise AppError("Нет сообщения с таким номером на этой ветке", code="memory_chapter", status=409)
        return found

    reg("chapters", view)
    reg("chapter_chunks", lambda p: {"chunks": store.chapter_chunks(db, _chat_id(p), _text(p, "chapter_id"))})
    reg("split", hand(lambda c, path, p, st, me: chapters.split(db, st, c, path, _message(p, path), me)))
    reg("merge", hand(lambda c, path, p, st, me: chapters.merge(db, st, c, path, _text(p, "chapter_id"), me)))
    reg("move_border", hand(lambda c, path, p, st, me: chapters.move_border(
        db, st, c, path, _text(p, "chapter_id"), _message(p, path), me)))
    reg("remove", hand(lambda c, path, p, st, me: chapters.remove(db, st, c, path, _text(p, "chapter_id"))))
    reg("restore", hand(lambda c, path, p, st, me: chapters.restore(db, st, c, path, _text(p, "chapter_id"), me)))
    reg("accept", hand(lambda c, path, p, st, me: chapters.accept(db, st, c, path, _text(p, "chapter_id"), me)))
    reg("edit", hand(lambda c, path, p, st, me: chapters.edit(
        db, st, c, path, _text(p, "chapter_id"), title=p.get("title"),
        gist=p.get("gist"), whole=p.get("whole") if "whole" in p else None)))
    reg("undo", hand(lambda c, path, p, st, me: chapters.undo(db, st)))

    def text_hand(fn: Any) -> Any:
        return hand(lambda c, path, p, st, me: fn(db, c, path, p, st))

    for name in ("summary_edit", "summary_lock", "summary_restore", "plot_edit", "plot_lock", "plot_restore"):
        reg(name, text_hand(getattr(actions, name)))

    def on_chat(payload: dict[str, Any]) -> str:
        chat_id = _chat_id(payload)
        if not store.is_enabled(db, chat_id):
            raise AppError("Память в этом чате выключена", code="memory_off")
        return chat_id

    def resummarize(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = on_chat(payload)
        cid = _text(payload, "chapter_id")
        actions.ask_resummarize(db, chat_id, api.ctx.chats.active_path(chat_id), cid, api.storage(chat_id))
        recall.invalidate(chat_id)
        diaglog.info(api, "action", "resummarize", "Запрошен повторный пересказ главы", chat_id=chat_id, chapter_id=cid)
        wake(chat_id, delay=0.1)
        api.notify("chapters", chat_id=chat_id)
        return {"queued": 1, "warning": _model_warning(chat_id), **view(payload)}

    def resummarize_all(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = on_chat(payload)
        path = api.ctx.chats.active_path(chat_id)
        chapters.refresh(db, chat_id, path)
        count = actions.ask_resummarize_all(db, chat_id, path, api.storage(chat_id))
        recall.invalidate(chat_id)
        diaglog.info(api, "action", "resummarize_all", f"Запрошен пересказ всех глав ({count})",
                     chat_id=chat_id, queued=count)
        wake(chat_id, delay=0.1)
        api.notify("chapters", chat_id=chat_id)
        return {"queued": count, "warning": _model_warning(chat_id), **view(payload)}

    def plot_rebuild(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = on_chat(payload)
        api.storage(chat_id).set("plot_force", True)
        wake(chat_id, delay=0.2)
        return view(payload)

    def member_set(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = on_chat(payload)
        character_id = _text(payload, "character_id")
        if not any(t["target"] == character_id for t in layers.targets(api.ctx, chat_id, faces=True)):
            raise AppError("Такого участника в чате нет", code="not_found", status=404)
        values = {k: bool(payload[k]) for k in ("remembers_all", "no_layer") if k in payload}
        store.set_member(db, chat_id, character_id, **values)
        return {"members": members_of(chat_id)}

    reg("resummarize", resummarize)
    reg("resummarize_all", resummarize_all)
    reg("plot_rebuild", plot_rebuild)
    reg("member_set", member_set)
    reg("summary_versions", lambda p: {"versions": actions.summary_versions(
        db, _chat_id(p), _text(p, "chapter_id"))})
    reg("plot_versions", lambda p: {"versions": actions.plot_versions(
        db, _chat_id(p), api.ctx.chats.active_path(_chat_id(p)))})
    reg("state", state)
    reg("set_enabled", set_enabled)
    reg("vectorize", vectorize)

    # Per-chat model override & global settings summary browser
    def chats_overview(_payload: dict[str, Any]) -> dict[str, Any]:
        return {"chats": store.all_memory_chats(db)}

    def chat_model_get(payload: dict[str, Any]) -> dict[str, Any]:
        return _chat_model_info(_chat_id(payload))

    def chat_model_set(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = _chat_id(payload)
        cur = store.chat_settings(db, chat_id)
        patch: dict[str, Any] = {}
        if "connection_id" in payload:
            new_conn = str(payload.get("connection_id") or "").strip()
            old_conn = str(cur.get("memory_connection") or "").strip()
            patch["memory_connection"] = new_conn
            if "model" not in payload and new_conn != old_conn:
                patch["memory_model_name"] = ""
        if "model" in payload:
            patch["memory_model_name"] = str(payload.get("model") or "").strip()
        store.update_chat_settings(db, chat_id, patch)
        return _chat_model_info(chat_id)

    reg("chats_overview", chats_overview)
    reg("chat_model_get", chat_model_get)
    reg("chat_model_set", chat_model_set)

    # «Развитие» layers and «Сейчас:» lines (layers.py)
    def layer_hand(fn: Any) -> Any:
        def run(payload: dict[str, Any]) -> dict[str, Any]:
            chat_id = on_chat(payload)
            storage = api.storage(chat_id)
            fn(api, chat_id, api.ctx.chats.active_path(chat_id), payload, storage)
            api.notify("layers", chat_id=chat_id)
            return layers.view(api, chat_id, storage)
        return run

    for name in ("layer_edit", "layer_lock", "layer_restore", "now_edit", "now_delete"):
        reg(name, layer_hand(getattr(layers, name)))

    def layers_view(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = _chat_id(payload)
        return layers.view(api, chat_id, api.storage(chat_id))

    def layers_refresh(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = on_chat(payload)
        storage = api.storage(chat_id)
        all_flag = bool(payload.get("all"))
        reset = layers.refresh(api, chat_id, payload)
        recall.invalidate(chat_id)
        diaglog.info(api, "action", "layers_refresh",
                     f"Запущено обновление развития ({'все главы' if all_flag else 'сбойные главы'})",
                     chat_id=chat_id, reset=reset)
        wake(chat_id, delay=0.1)
        api.notify("layers", chat_id=chat_id)
        return {"reset": reset, **layers.view(api, chat_id, storage)}

    def layer_transfer(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = on_chat(payload)
        done = layers.transfer(api, chat_id, payload)
        return {"done": done, **layers.view(api, chat_id, api.storage(chat_id))}

    async def now_write(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = on_chat(payload)
        written = await layers.now_write(api, chat_id, api.ctx.chats.active_path(chat_id), payload)
        api.notify("layers", chat_id=chat_id)
        return {"written": written, **layers.view(api, chat_id, api.storage(chat_id))}

    reg("layers", layers_view)
    reg("layers_refresh", layers_refresh)
    reg("layer_versions", lambda p: {"versions": layers.layer_versions(api, _chat_id(p), p)})
    reg("layer_chats", lambda p: {"chats": layers.transfer_chats(api, _chat_id(p), p)})
    reg("layer_transfer", layer_transfer)
    reg("now_write", now_write)

    # «Слово и нити» (threads.py)
    def thread_hand(fn: Any) -> Any:
        def run(payload: dict[str, Any]) -> dict[str, Any]:
            chat_id = on_chat(payload)
            storage = api.storage(chat_id)
            fn(api, chat_id, api.ctx.chats.active_path(chat_id), payload, storage)
            api.notify("threads", chat_id=chat_id)
            return threads.view(api, chat_id, storage)
        return run

    for name in ("thread_edit", "thread_status", "thread_lock", "thread_status_lock",
                 "thread_delete", "thread_restore", "thread_add"):
        reg(name, thread_hand(getattr(threads, name)))

    def threads_view(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = _chat_id(payload)
        return threads.view(api, chat_id, api.storage(chat_id))

    async def threads_check(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = on_chat(payload)
        storage = api.storage(chat_id)
        threads.refresh(api, chat_id, {"all": bool(payload.get("all"))})
        checked = {"new": 0, "changed": 0}
        if _models_allowed():
            path = api.ctx.chats.active_path(chat_id)
            checked = await threads.check_open(api, chat_id, path, work.Clients(api, chat_id, background=False))
        wake(chat_id, delay=0.2)
        return {"checked": checked, **threads.view(api, chat_id, storage)}

    def threads_refresh(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = on_chat(payload)
        storage = api.storage(chat_id)
        reset = threads.refresh(api, chat_id, payload)
        recall.invalidate(chat_id)
        diaglog.info(api, "action", "threads_refresh", "Запущен повтор «Слово и нити»", chat_id=chat_id, reset=reset)
        wake(chat_id, delay=0.1)
        api.notify("threads", chat_id=chat_id)
        return {"reset": reset, **threads.view(api, chat_id, storage)}

    reg("threads", threads_view)
    reg("threads_check", threads_check)
    reg("threads_refresh", threads_refresh)

    # «Лица», mini-cards of side characters (faces.py)
    def face_hand(fn: Any) -> Any:
        def run(payload: dict[str, Any]) -> dict[str, Any]:
            chat_id = on_chat(payload)
            storage = api.storage(chat_id)
            fn(api, chat_id, payload, storage)
            api.notify("faces", chat_id=chat_id)
            return faces.view(api, chat_id, storage, payload)
        return run

    for name in ("face_edit", "face_lock", "face_favourite", "face_use", "face_restore", "face_delete",
                 "face_undelete", "face_merge"):
        reg(name, face_hand(getattr(faces, name)))

    def faces_view(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = _chat_id(payload)
        return faces.view(api, chat_id, api.storage(chat_id), payload)

    def faces_refresh(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = on_chat(payload)
        storage = api.storage(chat_id)
        reset = faces.refresh(api, chat_id, payload)
        recall.invalidate(chat_id)
        diaglog.info(api, "action", "faces_refresh", "Запущено обновление лиц", chat_id=chat_id, reset=reset)
        wake(chat_id, delay=0.1)
        api.notify("faces", chat_id=chat_id)
        return {"reset": reset, **faces.view(api, chat_id, storage, payload)}

    def face_make_real(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = on_chat(payload)
        made = faces.face_make_real(api, chat_id, payload)
        api.notify("faces", chat_id=chat_id)
        return {"made": made, **faces.view(api, chat_id, api.storage(chat_id), payload)}

    def face_add(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = on_chat(payload)
        made = faces.face_add(api, chat_id, payload, api.storage(chat_id))
        api.notify("faces", chat_id=chat_id)
        return {"made": made, **faces.view(api, chat_id, api.storage(chat_id), payload)}

    reg("faces", faces_view)
    reg("faces_refresh", faces_refresh)
    reg("face_versions", lambda p: {"versions": faces.face_versions(api, p)})
    reg("face_make_real", face_make_real)
    reg("face_add", face_add)

    # Chat export/import (transfer.py)
    api.on_export(lambda chat_id: transfer.export(api, chat_id))

    def on_import(chat_id: str, data: dict[str, Any], id_map: dict[str, str]) -> None:
        if transfer.import_data(api, chat_id, data, id_map):
            api.notify("chapters", chat_id=chat_id)
            wake(chat_id, delay=1.0)

    api.on_import(on_import)

    # Whole-chat bulk analysis (bulk.py)
    def confirmed(payload: dict[str, Any]) -> None:
        if payload.get("confirmed") is not True:
            raise AppError("Сначала покажите цену и спросите, продолжать ли", code="memory_confirm", status=409)

    def bulk_estimate(payload: dict[str, Any]) -> dict[str, Any]:
        return bulk.estimate(api, _chat_id(payload))

    def bulk_start(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = _chat_id(payload)
        confirmed(payload)
        if not api.ctx.chats.active_path(chat_id):
            raise AppError("В чате ещё нет сообщений", code="memory_empty", status=409)
        found = bulk.start(api, chat_id)
        diaglog.info(api, "action", "bulk_start", f"Запущен разбор всего чата (запросов: {found.get('requests', 0)})",
                     chat_id=chat_id, requests=found.get("requests", 0))
        wake(chat_id, delay=0.1)
        api.notify("chapters", chat_id=chat_id)
        return {"estimate": found, "warning": _model_warning(chat_id) if found["requests"] else "",
                **bulk.state(api, chat_id)}

    def bulk_stop(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = _chat_id(payload)
        bulk.stop(api, chat_id)
        storage = api.storage(chat_id)
        cleared_force = len(storage.get("force", []) or [])
        storage.set("force", [])
        storage.set("plot_force", False)
        timer = timers.pop(chat_id, None)
        if timer is not None:
            timer.cancel()
        api.ctx.jobs.cancel(api.id, f"chat:{chat_id}")
        recall.invalidate(chat_id)
        diaglog.clear_activity(api, chat_id)
        diaglog.info(api, "action", "stop",
                     f"Остановлено пользователем (сброшено из очереди: {cleared_force})",
                     chat_id=chat_id, cleared_force=cleared_force)
        api.notify("chapters", chat_id=chat_id)
        return {"stopped": True, "cleared_force": cleared_force, **bulk.state(api, chat_id)}

    def logs_view(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = str(payload.get("chat_id") or "")
        all_chats = bool(payload.get("all"))
        level = str(payload.get("level") or "")
        limit = int(payload.get("limit") or 200)
        entries = diaglog.list_entries(api, chat_id=chat_id, all_chats=all_chats, level=level, limit=limit)
        return {
            "entries": list(reversed(entries)),
            "activity": diaglog.get_activity(chat_id) if chat_id else None,
            "log_path": str(diaglog.log_file(api) or ""),
            "error_count": sum(1 for e in entries if e.get("level") == "ERROR"),
        }

    def logs_export(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = str(payload.get("chat_id") or "")
        all_chats = bool(payload.get("all"))
        limit = int(payload.get("limit") or 400)
        text = diaglog.format_report(api, chat_id=chat_id, all_chats=all_chats, limit=limit)
        suffix = chat_id[:8] if chat_id and not all_chats else "all"
        return {"text": text, "filename": f"memory-log-{suffix}.log", "log_path": str(diaglog.log_file(api) or "")}

    def logs_clear(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = str(payload.get("chat_id") or "")
        all_chats = bool(payload.get("all"))
        cleared = diaglog.clear(api, chat_id=chat_id, all_chats=all_chats)
        return {"cleared": cleared}

    async def recall_test(payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = on_chat(payload)
        return await recall.test_query(api, cache, chat_id, _text(payload, "query"))

    reg("bulk_estimate", bulk_estimate)
    reg("bulk_start", bulk_start)
    reg("bulk_stop", bulk_stop)
    reg("bulk_state", lambda p: bulk.state(api, _chat_id(p)))
    reg("logs", logs_view)
    reg("logs_export", logs_export)
    reg("logs_clear", logs_clear)
    reg("recall_test", recall_test)

    def resume() -> None:
        timers.pop("resume", None)
        for row in db.fetchall("SELECT chat_id FROM plugin_data WHERE plugin_id = ? AND key = ?", (api.id, bulk.KEY)):
            if bulk.is_on(api, row["chat_id"]):
                wake(row["chat_id"], delay=0.2)

    try:
        timers["resume"] = asyncio.get_running_loop().call_later(RESUME_DELAY, resume)
    except RuntimeError:
        pass
