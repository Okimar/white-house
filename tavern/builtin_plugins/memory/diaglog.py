"""Persistent rotating diagnostic log (`data/logs/memory.log`) and live activity tracker for Memory++ v2.

Designed so the user can always see:
  1. What Memory++ is doing RIGHT NOW (stage, chapter, chunk, model, budget, elapsed seconds).
  2. Full chronological event/request/error history, copyable or downloadable in one tap.
"""

from __future__ import annotations

from collections import deque
import json
from pathlib import Path
import threading
from typing import Any

from tavern.util.ids import now_iso

MAX_MEMORY_ENTRIES = 600
MAX_LOG_BYTES = 2 * 1024 * 1024  # 2 MB per file, keep .1 and .2

STAGE_LABELS: dict[str, str] = {
    "vectors": "векторы",
    "borders": "границы глав",
    "summary": "пересказ",
    "plot": "сюжет",
    "faces": "лица",
    "layers": "развитие",
    "threads": "слово и нити",
    "recall": "активное вспоминание",
    "inject": "инъекция в промпт",
    "job": "фон",
    "action": "действие",
    "llm": "запрос к модели",
}

_RING: deque[dict[str, Any]] = deque(maxlen=MAX_MEMORY_ENTRIES)
_ACTIVITY: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


def log_file(api: Any) -> Path | None:
    """Path to `data/logs/memory.log`, or None if `api.ctx.paths.logs` is unavailable (e.g. unit test stub)."""
    try:
        logs_dir = api.ctx.paths.logs
        if not isinstance(logs_dir, Path):
            return None
        logs_dir.mkdir(parents=True, exist_ok=True)
        return logs_dir / "memory.log"
    except Exception:  # noqa: BLE001
        return None


def _rotate_if_needed(path: Path) -> None:
    try:
        if not path.exists() or path.stat().st_size < MAX_LOG_BYTES:
            return
        b2 = path.with_name(path.name + ".2")
        b1 = path.with_name(path.name + ".1")
        if b2.exists():
            b2.unlink(missing_ok=True)
        if b1.exists():
            b1.replace(b2)
        path.replace(b1)
    except Exception:  # noqa: BLE001
        pass


def _append_file(path: Path, entry: dict[str, Any]) -> None:
    try:
        _rotate_if_needed(path)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def _tail_file(path: Path, limit: int = 300) -> list[dict[str, Any]]:
    try:
        if not path.exists():
            return []
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        out: list[dict[str, Any]] = []
        for raw in lines[-limit:]:
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict):
                    out.append(obj)
            except json.JSONDecodeError:
                continue
        return out
    except Exception:  # noqa: BLE001
        return []


def record(api: Any, level: str, stage: str, event: str, msg: str, *,
           chat_id: str = "", notify: bool = True, **data: Any) -> dict[str, Any]:
    """Record one structured diagnostic entry into the in-memory ring and `data/logs/memory.log`."""
    lvl = str(level or "INFO").upper()
    clean_data = {k: v for k, v in data.items() if v is not None and v != ""}
    entry: dict[str, Any] = {
        "ts": now_iso(),
        "level": lvl,
        "chat_id": str(chat_id or ""),
        "stage": str(stage or "job"),
        "event": str(event or ""),
        "msg": str(msg or ""),
        "data": clean_data,
    }
    path = log_file(api)
    with _LOCK:
        _RING.append(entry)
        if path is not None:
            _append_file(path, entry)
    if api is not None:
        try:
            if lvl == "ERROR":
                api.log.warning("memory[%s/%s] %s %s", stage, event, msg, clean_data or "")
            elif lvl == "WARN":
                api.log.info("memory[%s/%s] %s %s", stage, event, msg, clean_data or "")
        except Exception:  # noqa: BLE001
            pass
        if notify:
            try:
                api.notify("log", chat_id=chat_id or "", entry=entry)
            except Exception:  # noqa: BLE001
                pass
    return entry


def info(api: Any, stage: str, event: str, msg: str, *, chat_id: str = "", notify: bool = True, **data: Any) -> dict[str, Any]:
    return record(api, "INFO", stage, event, msg, chat_id=chat_id, notify=notify, **data)


def warn(api: Any, stage: str, event: str, msg: str, *, chat_id: str = "", notify: bool = True, **data: Any) -> dict[str, Any]:
    return record(api, "WARN", stage, event, msg, chat_id=chat_id, notify=notify, **data)


def error(api: Any, stage: str, event: str, msg: str, *, chat_id: str = "", notify: bool = True, **data: Any) -> dict[str, Any]:
    return record(api, "ERROR", stage, event, msg, chat_id=chat_id, notify=notify, **data)


def set_activity(api: Any, chat_id: str, *, stage: str | None = None, detail: str | None = None,
                 chapter_id: str | None = None, chapter_no: int | None = None, chapter_title: str | None = None,
                 model: str | None = None, connection: str | None = None,
                 est_tokens: int | None = None, budget: int | None = None,
                 request_started_at: str | None = None, clear_request: bool = False,
                 only_if_active: bool = False) -> dict[str, Any]:
    """Update live activity for `chat_id` and broadcast an `activity` notice."""
    now = now_iso()
    with _LOCK:
        if only_if_active and chat_id not in _ACTIVITY:
            return {}
        prev = dict(_ACTIVITY.get(chat_id) or {})
        new_stage = stage if stage is not None else prev.get("stage", "job")
        new_chap = chapter_id if chapter_id is not None else prev.get("chapter_id", "")
        same_unit = prev.get("stage") == new_stage and prev.get("chapter_id") == new_chap and prev.get("started_at")
        act: dict[str, Any] = {
            "chat_id": chat_id,
            "stage": new_stage,
            "stage_label": STAGE_LABELS.get(new_stage, new_stage),
            "detail": detail if detail is not None else prev.get("detail", ""),
            "chapter_id": new_chap,
            "chapter_no": chapter_no if chapter_no is not None else prev.get("chapter_no"),
            "chapter_title": chapter_title if chapter_title is not None else prev.get("chapter_title", ""),
            "model": model if model is not None else prev.get("model", ""),
            "connection": connection if connection is not None else prev.get("connection", ""),
            "est_tokens": est_tokens if est_tokens is not None else prev.get("est_tokens"),
            "budget": budget if budget is not None else prev.get("budget"),
            "started_at": prev["started_at"] if same_unit else now,
            "updated_at": now,
            "request_started_at": (
                "" if clear_request else (request_started_at if request_started_at is not None else prev.get("request_started_at", ""))
            ),
        }
        _ACTIVITY[chat_id] = act
        snapshot = dict(act)
    if api is not None:
        try:
            api.notify("activity", chat_id=chat_id, activity=snapshot)
        except Exception:  # noqa: BLE001
            pass
    return snapshot


def get_activity(chat_id: str) -> dict[str, Any] | None:
    with _LOCK:
        act = _ACTIVITY.get(chat_id)
        return dict(act) if act else None


def clear_activity(api: Any, chat_id: str) -> None:
    with _LOCK:
        had = _ACTIVITY.pop(chat_id, None) is not None
    if had and api is not None:
        try:
            api.notify("activity", chat_id=chat_id, activity=None)
        except Exception:  # noqa: BLE001
            pass


def list_entries(api: Any, *, chat_id: str = "", all_chats: bool = False,
                 level: str = "", limit: int = 200) -> list[dict[str, Any]]:
    """Return chronological entries matching filters (most recent `limit`)."""
    with _LOCK:
        items = list(_RING)
    if not items:
        path = log_file(api)
        if path is not None:
            items = _tail_file(path, limit=max(limit, 300))
    if not all_chats and chat_id:
        items = [e for e in items if e.get("chat_id") in (chat_id, "")]
    lvl = (level or "").strip().upper()
    if lvl == "ERROR":
        items = [e for e in items if e.get("level") == "ERROR"]
    elif lvl == "WARN":
        items = [e for e in items if e.get("level") in ("WARN", "ERROR")]
    return items[-max(1, int(limit or 200)):]


def clear(api: Any, *, chat_id: str = "", all_chats: bool = False) -> int:
    """Clear matching entries from memory and truncate `memory.log` when clearing all."""
    with _LOCK:
        before = len(_RING)
        if all_chats or not chat_id:
            _RING.clear()
            removed = before
        else:
            kept = [e for e in _RING if e.get("chat_id") != chat_id]
            _RING.clear()
            _RING.extend(kept)
            removed = before - len(_RING)
    if all_chats or not chat_id:
        path = log_file(api)
        if path is not None:
            try:
                path.write_text("", encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass
    return removed


def format_line(entry: dict[str, Any]) -> str:
    ts = str(entry.get("ts") or "")[:23].replace("T", " ")
    lvl = str(entry.get("level") or "INFO")
    stage = str(entry.get("stage") or "")
    event = str(entry.get("event") or "")
    tag = f"{stage}/{event}" if event else stage
    msg = str(entry.get("msg") or "")
    data = entry.get("data") or {}
    tail = ""
    if data:
        parts = [f"{k}={v}" for k, v in data.items()]
        tail = " | " + " ".join(parts)
    return f"[{ts}] [{lvl}] [{tag}] {msg}{tail}"


def format_report(api: Any, chat_id: str = "", *, all_chats: bool = False, limit: int = 400) -> str:
    """Build a self-contained plain-text diagnostic report ready to paste to developers."""
    from . import bulk, chapters, store, work

    lines: list[str] = [
        "=== Memory++ v2 Diagnostic Report ===",
        f"generated_at: {now_iso()}",
        f"chat_id: {chat_id or '(all)'}",
        f"log_file: {log_file(api) or '(in-memory only)'}",
    ]
    if api is not None:
        try:
            s = api.settings
            lines.append(f"models_allowed: {work.models_allowed(api)}")
            conn_id, model_override = work.resolve_model_target(api, chat_id or None)
            cinfo = api.connection_info(conn_id, model_override, chat_id or None)
            lines.append(
                f"model_target: conn={conn_id or '(default)'} ({cinfo.get('name') or '-'}, kind={cinfo.get('kind') or '-'}) "
                f"model={model_override or cinfo.get('model') or '-'} "
                f"window={cinfo.get('max_context_tokens') or 0} max_tokens={cinfo.get('max_tokens') or 0} "
                f"ratio={cinfo.get('token_ratio') or 1.0}"
            )
            if work._LEARNED_CAP:
                lines.append(f"learned_caps: {dict(work._LEARNED_CAP)}")
            lines.append(
                f"settings: summaries={bool(s.get('summaries'))} plot={bool(s.get('plot'))} "
                f"development={bool(s.get('development'))} threads={bool(s.get('threads'))} "
                f"faces={bool(s.get('faces'))} recall={bool(s.get('recall'))} "
                f"max_input_tokens={s.get('max_input_tokens')} chapter_size={s.get('chapter_size')} "
                f"summary_tokens={s.get('summary_tokens')}"
            )
            if chat_id:
                job = api.job_status(f"chat:{chat_id}")
                lines.append(f"job: {json.dumps(job, ensure_ascii=False)}")
                act = get_activity(chat_id)
                lines.append(f"activity: {json.dumps(act, ensure_ascii=False) if act else 'none'}")
                forced = api.storage(chat_id).get("force", []) or []
                lines.append(f"forced_queue ({len(forced)}): {forced}")
                bstate = bulk.state(api, chat_id)
                lines.append(f"bulk: on={bstate.get('on')} left={bstate.get('left')} failed={bstate.get('failed')} steps={bstate.get('steps')}")
                db = api.ctx.db
                path = api.ctx.chats.active_path(chat_id)
                placed = chapters.placed(store.chapter_rows(db, chat_id), path)
                sums = store.current_summaries(db, chat_id)
                lines.append(f"--- Chapters ({len(placed)}) ---")
                for idx, p in enumerate(placed, 1):
                    r = p.row
                    cur = sums.get(r["id"])
                    err = f" error={r.get('error')!r}" if r.get("error") else ""
                    lines.append(
                        f"  #{idx} id={r['id'][:8]} range=№{chapters.number_of(path[p.lo])}-№{chapters.number_of(path[p.hi])} "
                        f"state={r['state']} tries={r.get('tries') or 0} locked={bool(cur and cur['locked'])} "
                        f"queued={r['id'] in forced} title={r.get('title')!r}{err}"
                    )
                for label, table in (("layers", store.LAYER_RUNS), ("threads", store.THREAD_RUNS), ("faces", store.FACE_RUNS)):
                    failed = [r for r in store.runs(db, table, chat_id).values() if r.get("state") == "failed"]
                    if failed:
                        lines.append(f"--- Failed {label} runs ({len(failed)}) ---")
                        for r in failed:
                            lines.append(f"  chapter={r['chapter_id'][:8]} tries={r.get('tries')} error={r.get('error')!r}")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"(snapshot error: {exc})")

    entries = list_entries(api, chat_id=chat_id, all_chats=all_chats, limit=limit)
    lines.append(f"--- Events ({len(entries)}) ---")
    for e in entries:
        lines.append(format_line(e))
    return "\n".join(lines) + "\n"
