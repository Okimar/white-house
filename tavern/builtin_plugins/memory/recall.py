"""Always-in-prompt compact chapter index and optional fast Active Recall before generating a reply.

v2 design:
  * Passive vector/keyword memory alone fails when history still fits in 200k context (chapters never leave
    the window until 150k+ tokens) or when chapters were never entered because the reply didn't match an anchor
    keyword.
  * `chapter_index()` emits a compact `[Оглавление истории]` listing every closed chapter (with its short
    `gist` or fallback excerpt) unconditionally when chapters exist on the active branch.
  * `active_recall()` optionally makes one fast JSON request (`RECALL_SCHEMA`, bounded timeout) asking the
    memory model which chapters (`mode="summary"` or exact verbatim `"messages"` from_no..to_no), faces, or
    threads should be pulled for this reply. Any failure/timeout is swallowed cleanly so replies never stall.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from tavern.core.assembly import Extra
from tavern.core.llm import StructuredOutputError
from tavern.core.prompt import estimate_tokens
from tavern.errors import AppError
from tavern.plugins.manager import PluginRefused
from tavern.providers.base import ProviderError

from . import chapters, pieces, prompts, work

log = logging.getLogger(__name__)

INDEX_MAX_TOKENS = 1200
INDEX_DROP_RANK = 55
RECALL_MAX_CHAPTERS = 3
RECALL_MAX_FACES = 4
RECALL_MAX_THREADS = 6
RECALL_MSG_TOKENS = 1200
RECALL_TIMEOUT = 12.0

_MD_STRIP = re.compile(r"[#*_`>]+")
_CODE_NUM = re.compile(r"^[CFT](\d+)$", re.IGNORECASE)


def plain_preview(text: str, limit: int = 160) -> str:
    """Strip common Markdown markers and collapse whitespace for clean index/UI previews."""
    cleaned = _MD_STRIP.sub("", text or "")
    cleaned = " ".join(cleaned.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit - 1].rstrip() + "…"


def _chapter_gist(p: chapters.Placed, sums: dict[str, dict[str, Any]], path: list[dict[str, Any]]) -> str:
    gist = " ".join(str(p.row.get("gist") or "").split())
    if gist:
        return gist
    summary = (sums.get(p.row["id"]) or {}).get("text", "")
    if summary.strip():
        return prompts.default_gist(summary)
    span = chapters.eligible_in(path, p.lo, p.hi)
    if span:
        return plain_preview(span[0].get("content") or "", 140)
    return ""


def chapter_index(placed_rows: list[chapters.Placed], sums: dict[str, dict[str, Any]],
                  path: list[dict[str, Any]], *, max_tokens: int = INDEX_MAX_TOKENS) -> str:
    """Compact `[Оглавление истории]` table of non-deleted chapters on the active branch."""
    if not placed_rows:
        return ""
    lines: list[str] = []
    for num, p in enumerate(placed_rows, 1):
        if p.row["state"] == "deleted":
            continue
        first_no = chapters.number_of(path[p.lo])
        last_no = chapters.number_of(path[p.hi])
        title = p.row.get("title") or ""
        head = f"Глава {num} (№{first_no}–{last_no})" + (f" «{title}»" if title else "")
        gist = _chapter_gist(p, sums, path)
        lines.append(f"{head}: {gist}" if gist else head)
    if not lines:
        return ""
    # Trim middle entries if a multi-hundred-chapter chat exceeds `max_tokens`, preserving start and newest chapters
    header = "[Оглавление истории — краткая карта закрытых глав]"
    while len(lines) > 4 and estimate_tokens(header + "\n" + "\n".join(lines)) > max_tokens:
        mid = len(lines) // 2
        del lines[mid]
    return header + "\n" + "\n".join(lines)


def _index_num(code: Any, limit: int) -> int | None:
    if not isinstance(code, str):
        return None
    m = _CODE_NUM.match(code.strip())
    if not m:
        return None
    idx = int(m.group(1))
    return idx if 1 <= idx <= limit else None


def _chapter_messages_extra(p: chapters.Placed, num: int, path: list[dict[str, Any]],
                            from_no: int | None, to_no: int | None) -> Extra | None:
    span = chapters.eligible_in(path, p.lo, p.hi)
    if not span:
        return None
    min_no = chapters.number_of(span[0])
    max_no = chapters.number_of(span[-1])
    lo_no = max(min_no, int(from_no)) if isinstance(from_no, int) else min_no
    hi_no = min(max_no, int(to_no)) if isinstance(to_no, int) else max_no
    if hi_no < lo_no:
        lo_no, hi_no = hi_no, lo_no
    picked = [m for m in span if lo_no <= chapters.number_of(m) <= hi_no]
    if not picked:
        picked = span[:6]
        lo_no = chapters.number_of(picked[0])
        hi_no = chapters.number_of(picked[-1])
    lines = prompts.thread_lines(picked, "Пользователь", max_tokens=RECALL_MSG_TOKENS)
    if not lines:
        return None
    return Extra(
        text=f"[Углубление в память: Глава {num}, сообщения №{lo_no}–{hi_no}]\n" + "\n".join(lines),
        source=f"plugin:memory:recall:msgs:{p.row['id']}",
        label=f"Углубление: Глава {num} (№{lo_no}–{hi_no})",
        place="memory",
        drop_rank=70,
        order=p.lo,
    )


def _chapter_summary_extra(p: chapters.Placed, num: int, sums: dict[str, dict[str, Any]],
                           path: list[dict[str, Any]]) -> Extra | None:
    cid = p.row["id"]
    summary = (sums.get(cid) or {}).get("text", "").strip()
    text = summary or _chapter_gist(p, sums, path)
    if not text:
        return None
    title = p.row.get("title") or ""
    head = f"Глава {num}" + (f". {title}" if title else "")
    return Extra(
        text=f"[Вспомнено из памяти: {head}]\n{text}",
        source=f"plugin:memory:recall:sum:{cid}",
        label=f"Вспомнено: {head}",
        place="memory",
        drop_rank=42,
        order=p.lo,
    )


async def active_recall(api: Any, job: Any, history: list[dict[str, Any]],
                        placed_rows: list[chapters.Placed], sums: dict[str, dict[str, Any]],
                        active_faces: list[dict[str, Any]], active_threads: list[tuple[dict[str, Any], Any]],
                        scan: list[str]) -> dict[str, Any]:
    """Optional fast JSON lookup before replying: returns recalled chapter extras + face/thread ids."""
    empty = {"extras": [], "chapter_ids": set(), "face_ids": set(), "thread_ids": set(), "used": False, "error": ""}
    if not api.settings.get("recall", True):
        return empty
    live_chapters = [(num, p) for num, p in enumerate(placed_rows, 1) if p.row["state"] != "deleted"]
    if not scan or (not live_chapters and not active_faces and not active_threads):
        return empty
    if not work.models_allowed(api):
        return empty

    recent = [f"• {' '.join(t.split())[:350]}" for t in scan[-4:] if t and t.strip()]
    if not recent:
        return empty
    c_lines: list[str] = []
    for idx, (num, p) in enumerate(live_chapters, 1):
        first_no = chapters.number_of(history[p.lo])
        last_no = chapters.number_of(history[p.hi])
        title = p.row.get("title") or ""
        gist = _chapter_gist(p, sums, history)
        c_lines.append(f"C{idx}: Глава {num} (№{first_no}–{last_no})" + (f" «{title}»" if title else "") +
                       (f" — {gist}" if gist else ""))
    f_lines = [
        f"F{idx}: {f['name']}" + (f" ({', '.join(f['aliases'])})" if f.get("aliases") else "")
        for idx, f in enumerate(active_faces, 1)
    ]
    t_lines = [
        f"T{idx}: [{row['kind']}] «{' '.join((row['quote'] or '').split())[:90]}»"
        for idx, (row, _) in enumerate(active_threads, 1)
    ]
    messages = prompts.recall_messages(recent, c_lines, f_lines, t_lines)
    chat_id = job.chat["id"]
    try:
        clients = work.Clients(api, chat_id, background=False)
        llm = clients.get("recall")
        value = await asyncio.wait_for(llm.generate_json(messages, schema=prompts.RECALL_SCHEMA), timeout=RECALL_TIMEOUT)
    except (PluginRefused, ProviderError, StructuredOutputError, AppError, asyncio.TimeoutError) as exc:
        msg = str(exc).strip()[:160] or exc.__class__.__name__
        log.debug("Memory active recall skipped for chat %s: %s", chat_id, msg)
        return {**empty, "error": msg}
    except Exception as exc:  # noqa: BLE001 - recall must never block chat reply
        msg = str(exc).strip()[:160] or exc.__class__.__name__
        log.warning("Memory active recall error for chat %s: %s", chat_id, msg)
        return {**empty, "error": msg}

    extras: list[Extra] = []
    chapter_ids: set[str] = set()
    for item in (value.get("chapters") or [])[:RECALL_MAX_CHAPTERS]:
        if not isinstance(item, dict):
            continue
        idx = _index_num(item.get("id"), len(live_chapters))
        if idx is None:
            continue
        num, p = live_chapters[idx - 1]
        cid = p.row["id"]
        if cid in chapter_ids:
            continue
        mode = str(item.get("mode") or "summary").strip().lower()
        extra = None
        if mode == "messages":
            extra = _chapter_messages_extra(p, num, history, item.get("from_no"), item.get("to_no"))
        if extra is None:
            extra = _chapter_summary_extra(p, num, sums, history)
        if extra is not None:
            extras.append(extra)
            chapter_ids.add(cid)

    face_ids: set[str] = set()
    for code in (value.get("faces") or [])[:RECALL_MAX_FACES]:
        idx = _index_num(code, len(active_faces))
        if idx is not None:
            face_ids.add(active_faces[idx - 1]["id"])

    thread_ids: set[str] = set()
    for code in (value.get("threads") or [])[:RECALL_MAX_THREADS]:
        idx = _index_num(code, len(active_threads))
        if idx is not None:
            thread_ids.add(active_threads[idx - 1][0]["id"])

    return {
        "extras": extras,
        "chapter_ids": chapter_ids,
        "face_ids": face_ids,
        "thread_ids": thread_ids,
        "used": True,
        "error": "",
    }
