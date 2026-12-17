"""Always-in-prompt compact chapter index and Smart 3-Level Autonomous Recall before generating a reply.

Architecture:
  * `[Оглавление истории]` stays at `place="memory"` (stable across turns, preserves 200k KV-cache).
  * Smart Recall (`recall_mode`: `smart` | `always` | `off`):
      - Local 0ms hybrid pre-search (vectors + keywords over allowed chunks `k:*`, summaries `s:*`, faces, threads)
        plus memory/past cue detection. Plain scene-continuation turns incur 0 LLM calls.
      - Per-`(chat_id, speaker_id)` branch-safe sticky scene cache (`recall_sticky` turns) avoids re-digging the
        same facts on consecutive turns and invalidates immediately on branch switch, rollback, regenerate, or edit.
      - 4 autonomous tools (up to 4 steps): `search_memory`, `read_chapter`, `read_chunks`, `read_messages`,
        with strict group-chat isolation (`allowed_placed` + open tail only).
      - Result (`brief`, `chunks`, `messages`, or `summary`) is injected as ONE framed block at
        `place="depth", depth=recall_depth` (default `1`, right before the latest user message, KV-cache safe!).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from tavern.core.assembly import Extra
from tavern.core.llm import StructuredOutputError
from tavern.core.prompt import estimate_tokens
from tavern.errors import AppError
from tavern.plugins.manager import PluginRefused
from tavern.providers.base import ChatMessage, ProviderError
from tavern.services import character_tree

from . import chapters, diaglog, faces, pieces, prompts, search, store, threads, work

log = logging.getLogger(__name__)

INDEX_MAX_TOKENS = 1200
INDEX_DROP_RANK = 55
RECALL_MAX_CHAPTERS = 3
RECALL_MAX_FACES = 4
RECALL_MAX_THREADS = 6
RECALL_MSG_TOKENS = 1200
RECALL_CHUNK_TOKENS = 1400
RECALL_MAX_TOTAL_TOKENS = 2000
RECALL_TIMEOUT = 20.0
MAX_RECALL_STEPS = 4

_MD_STRIP = re.compile(r"[#*_`>]+")
_CODE_NUM = re.compile(r"^[CFT](\d+)$", re.IGNORECASE)
_MEMORY_CUE_RE = re.compile(
    r"помн|забы|обеща|кля|услови|сделк|долг|тайн|секрет|парол|договор|тогда|раньш|прошл|вчера|"
    r"архив|глав|кто\s+так|что\s+(?:там\s+)?был|о\s+ч[её]м|remember|forgot|promis|vow|secret|deal|debt|password|earlier|before",
    re.IGNORECASE,
)

# Sticky scene cache: (chat_id, speaker_id) -> cached recall entry
_SCENE_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def invalidate(chat_id: str) -> None:
    """Drop all cached recall snapshots for `chat_id` (after chapter edits, resummarize, stop)."""
    for key in [k for k in _SCENE_CACHE if k[0] == chat_id]:
        _SCENE_CACHE.pop(key, None)


def invalidate_all() -> None:
    """Drop every cached recall snapshot across all chats (explicit cache reset)."""
    _SCENE_CACHE.clear()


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


def _as_int(v: Any) -> int | None:
    try:
        return int(str(v).strip().lstrip("№#").strip())
    except (TypeError, ValueError):
        return None


def _recent_messages_for_recall(history: list[dict[str, Any]], scan: list[str]) -> list[str]:
    """Full latest message (up to 2500 chars) + tails of previous 2 messages so navigator is never blind."""
    eligible = [m for m in history if pieces.eligible(m)]
    if eligible:
        tail = eligible[-3:]
        out: list[str] = []
        for idx, m in enumerate(tail):
            who = m.get("name") or m.get("role") or ""
            content = " ".join((m.get("content") or "").split())
            if not content:
                continue
            text = content[:2500] if idx == len(tail) - 1 else content[-600:]
            out.append(f"• {who}: {text}" if who else f"• {text}")
        if out:
            return out
    return [f"• {' '.join(t.split())[:1200]}" for t in scan[-3:] if t and t.strip()]


def _allowed_message_indices(all_placed: list[chapters.Placed], allowed_placed: list[chapters.Placed],
                             history_len: int) -> set[int]:
    """Message indices the current speaker is allowed to read (their allowed chapters + open tail)."""
    allowed: set[int] = set()
    for p in allowed_placed:
        allowed.update(range(p.lo, p.hi + 1))
    open_start = chapters.open_start(all_placed)
    allowed.update(range(open_start, history_len))
    return allowed


def _local_presearch(
    api: Any,
    cache: store.VectorCache | None,
    job: Any,
    history: list[dict[str, Any]],
    live_chapters: list[tuple[int, chapters.Placed]],
    sums: dict[str, dict[str, Any]],
    chunks_map: dict[str, list[dict[str, Any]]],
    active_faces: list[dict[str, Any]],
    active_threads: list[tuple[dict[str, Any], Any]],
    recent_texts: list[str],
) -> tuple[list[str], set[str], bool, str]:
    """0ms hybrid local pre-search (vectors + keywords) over allowed chunks, chapters, faces, threads."""
    if not recent_texts:
        return [], set(), False, "empty"
    latest = recent_texts[-1]
    cue_match = bool(_MEMORY_CUE_RE.search(latest))

    stems = search.query_stems(recent_texts[-3:])
    candidates: list[search.Candidate] = []
    chap_by_code: dict[str, tuple[int, int, chapters.Placed]] = {}
    chunk_meta: dict[str, tuple[int, int, dict[str, Any]]] = {}

    for c_idx, (num, p) in enumerate(live_chapters, 1):
        cid = p.row["id"]
        chap_by_code[cid] = (c_idx, num, p)
        saved = chunks_map.get(cid) or []
        if saved:
            for ch in saved:
                key = "k:" + ch["id"]
                chunk_meta[key] = (c_idx, num, ch)
                candidates.append(search.Candidate(
                    key, ch["last_id"], p.lo, pieces.text_hash(ch["text"]),
                    estimate_tokens(ch["text"]), tuple(pieces.keywords(ch["text"])),
                ))
        elif cid in sums and sums[cid]["text"].strip():
            text = sums[cid]["text"]
            candidates.append(search.Candidate(
                "s:" + cid, p.row["last_id"], p.lo, pieces.text_hash(text),
                estimate_tokens(text), tuple(pieces.keywords(text)),
            ))

    hints: list[str] = []
    top_chapters: set[str] = set()
    if candidates:
        model = api.vectors_model()
        vectors = cache.get(api.ctx.db, job.chat["id"], model) if (cache and model) else {}
        meaning = getattr(job, "meaning", None)
        queries = []
        if meaning is not None and getattr(meaning, "queries", None) and not meaning.error and meaning.model == model:
            queries = [search.unit(q) for q in meaning.queries]
        threshold = float(character_tree.retrieval_settings(api.ctx)["threshold"])
        scored = search.score(candidates, vectors, queries, stems, threshold)
        for item in scored[:3]:
            pid = item.candidate.piece_id
            if pid.startswith("k:") and pid in chunk_meta:
                c_idx, num, ch = chunk_meta[pid]
                top_chapters.add(ch["chapter_id"])
                hints.append(
                    f"- C{c_idx} (Глава {num}, Чанк {ch['idx']}, №{ch['first_no']}–№{ch['last_no']}): "
                    f"{plain_preview(ch['text'], 160)}"
                )
            elif pid.startswith("s:"):
                cid = pid[2:]
                if cid in chap_by_code:
                    c_idx, num, p = chap_by_code[cid]
                    top_chapters.add(cid)
                    hints.append(f"- C{c_idx} (Глава {num}): {plain_preview(sums[cid]['text'], 160)}")

    # Also check face / thread keyword overlap
    entity_hit = False
    if stems:
        for f in active_faces:
            if stems & set(pieces.keywords(f["name"] + " " + " ".join(f.get("aliases") or []))):
                entity_hit = True
                break
        if not entity_hit:
            for row, _ in active_threads:
                if len(stems & set(row.get("keywords") or ())) >= 2:
                    entity_hit = True
                    break

    if hints:
        return hints, top_chapters, True, "local_hits"
    if cue_match:
        return hints, top_chapters, True, "memory_cue"
    if entity_hit:
        return hints, top_chapters, True, "entity_match"
    return [], set(), False, "no_signal"


def _local_search_tool(
    query: str,
    live_chapters: list[tuple[int, chapters.Placed]],
    sums: dict[str, dict[str, Any]],
    chunks_map: dict[str, list[dict[str, Any]]],
    history: list[dict[str, Any]],
    allowed_indices: set[int],
) -> str:
    """0ms local keyword/substring search across allowed chunks, summaries, and messages."""
    q = " ".join((query or "").split()).strip()
    if not q:
        return "search_memory: empty query"
    q_low = q.casefold()
    q_stems = search.query_stems([q])
    hits: list[tuple[float, str]] = []

    for c_idx, (num, p) in enumerate(live_chapters, 1):
        cid = p.row["id"]
        for ch in chunks_map.get(cid) or []:
            txt = ch["text"]
            score = 0.0
            if q_low in txt.casefold():
                score += 3.0
            if q_stems:
                score += len(q_stems & set(pieces.keywords(txt))) * 0.8
            if score > 0:
                hits.append((score, f"C{c_idx} / Глава {num}, Чанк {ch['idx']} (№{ch['first_no']}–№{ch['last_no']}): {plain_preview(txt, 220)}"))
        if cid in sums and sums[cid]["text"].strip():
            txt = sums[cid]["text"]
            score = (2.5 if q_low in txt.casefold() else 0.0) + (len(q_stems & set(pieces.keywords(txt))) * 0.6 if q_stems else 0.0)
            if score > 0:
                hits.append((score, f"C{c_idx} / Глава {num} (пересказ): {plain_preview(txt, 220)}"))

    for i in sorted(allowed_indices):
        if i < 0 or i >= len(history):
            continue
        m = history[i]
        if not pieces.eligible(m):
            continue
        content = m.get("content") or ""
        score = (3.5 if q_low in content.casefold() else 0.0) + (len(q_stems & set(pieces.keywords(content))) * 0.7 if q_stems else 0.0)
        if score >= 1.4:
            no = chapters.number_of(m)
            who = m.get("name") or m.get("role") or ""
            hits.append((score, f"Сообщение №{no} ({who}): {plain_preview(content, 200)}"))

    hits.sort(key=lambda x: -x[0])
    if not hits:
        return f"[search_memory «{q}»]: совпадений в доступных главах не найдено."
    return f"[search_memory «{q}»]\n" + "\n".join(f"- {line}" for _, line in hits[:5])


def _frame_recalled_extra(blocks: list[str], label: str, depth: int) -> Extra | None:
    """Wrap all recalled memory blocks into ONE KV-cache-safe `depth` Extra with hard past-event framing."""
    clean = [b.strip() for b in blocks if b and b.strip()]
    if not clean:
        return None
    body = prompts.shorten("\n\n".join(clean), RECALL_MAX_TOTAL_TOKENS)
    framed = (
        "[СПРАВКА ПАМЯТИ — события прошлого, извлечены для контекста этого ответа. "
        "НЕ повторяй их как текущее действие и НЕ путай с текущей сценой.]\n"
        f"{body}\n"
        "[/СПРАВКА ПАМЯТИ]"
    )
    return Extra(
        text=framed,
        source="plugin:memory:recall:brief",
        label=label,
        place="depth",
        depth=max(0, int(depth)),
        role="system",
        drop_rank=68,
    )


async def active_recall(
    api: Any,
    job: Any,
    history: list[dict[str, Any]],
    placed_rows: list[chapters.Placed],
    sums: dict[str, dict[str, Any]],
    active_faces: list[dict[str, Any]],
    active_threads: list[tuple[dict[str, Any], Any]],
    scan: list[str],
    *,
    cache: store.VectorCache | None = None,
    speaker_id: str = "",
    speaker_name: str = "",
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Smart autonomous 3-level drill-down retriever (Глава -> Чанки -> Исходные сообщения) before replying."""
    empty = {"extras": [], "chapter_ids": set(), "face_ids": set(), "thread_ids": set(),
             "used": False, "error": "", "trace": [], "reason": "", "brief": "", "local_hints": []}
    mode = str(api.settings.get("recall_mode") or "smart").strip().lower()
    if not force and (not api.settings.get("recall", True) or mode == "off"):
        return {**empty, "reason": "off"}
    live_chapters = [(num, p) for num, p in enumerate(placed_rows, 1) if p.row["state"] != "deleted"]
    if not live_chapters and not active_faces and not active_threads:
        return {**empty, "reason": "nothing_to_recall"}
    if not work.models_allowed(api):
        return {**empty, "reason": "models_not_allowed"}

    recent = _recent_messages_for_recall(history, scan)
    if not recent:
        return {**empty, "reason": "no_recent"}

    chat_id = job.chat["id"]
    db = api.ctx.db
    chunks_map = store.chunks_by_chapter(db, chat_id)
    all_placed = [p for p in chapters.placed(store.chapter_rows(db, chat_id), history) if p.row["state"] != "deleted"]
    allowed_indices = _allowed_message_indices(all_placed, [p for _, p in live_chapters], len(history))

    local_hints, top_chapters, has_signal, reason = _local_presearch(
        api, cache, job, history, live_chapters, sums, chunks_map, active_faces, active_threads, recent,
    )

    # Check branch-safe & speaker-isolated scene cache:
    # 1) Exact same turn (regenerate / retry / delete-and-resend of identical message): always reuse the
    #    cached recall result verbatim without calling the recall LLM again, so identical requests build
    #    identical prompts.
    # 2) Forward turns on the same branch: reuse sticky recall for `recall_sticky` turns unless topic changed.
    sticky_turns = max(0, int(api.settings.get("recall_sticky", 3)))
    depth = max(0, int(api.settings.get("recall_depth", 1)))
    cache_key = (chat_id, speaker_id or "")
    history_ids = {m["id"] for m in history}
    tip_id = history[-1]["id"] if history else ""
    tip_key = character_tree.turn_key(history)
    cached = _SCENE_CACHE.get(cache_key) if (not force and not dry_run) else None
    if cached is not None:
        same_turn = (
            bool(tip_id)
            and cached.get("tip_key") == tip_key
            and cached.get("mode") == mode
            and cached.get("depth") == depth
        )
        if same_turn:
            diaglog.info(api, "recall", "same_turn_cache", "Повтор того же запроса: переиспользован результат recall",
                         chat_id=chat_id, speaker=speaker_name or speaker_id)
            return {
                "extras": list(cached["extras"]),
                "chapter_ids": set(cached["chapter_ids"]),
                "face_ids": set(cached["face_ids"]),
                "thread_ids": set(cached["thread_ids"]),
                "used": bool(cached.get("used", True)),
                "error": "",
                "trace": [f"same_turn({', '.join(cached['trace']) or 'recall'})"],
                "reason": "same_turn_cache",
                "brief": cached.get("brief", ""),
                "local_hints": local_hints,
            }
        same_branch_forward = cached["tip_id"] in history_ids and len(history) > cached["hist_len"]
        new_topic = bool(top_chapters and not top_chapters.issubset(cached["chapter_ids"]))
        has_payload = bool(cached["extras"] or cached["face_ids"] or cached["thread_ids"])
        if same_branch_forward and sticky_turns > 0 and cached["left"] > 0 and has_payload and not new_topic and not (mode == "always"):
            cached["left"] -= 1
            cached["hist_len"] = len(history)
            cached["tip_id"] = tip_id
            cached["tip_key"] = tip_key
            diaglog.info(api, "recall", "cache_hit", f"Переиспользована справка из кэша сцены (осталось ходов: {cached['left']})",
                         chat_id=chat_id, speaker=speaker_name or speaker_id)
            return {
                "extras": list(cached["extras"]),
                "chapter_ids": set(cached["chapter_ids"]),
                "face_ids": set(cached["face_ids"]),
                "thread_ids": set(cached["thread_ids"]),
                "used": True,
                "error": "",
                "trace": [f"cache({', '.join(cached['trace']) or 'recall'})"],
                "reason": "scene_cache",
                "brief": cached.get("brief", ""),
                "local_hints": local_hints,
            }
        if not same_branch_forward:
            _SCENE_CACHE.pop(cache_key, None)

    if not force and mode == "smart" and not has_signal:
        return {**empty, "reason": "skipped:no_signal"}

    c_lines: list[str] = []
    for idx, (num, p) in enumerate(live_chapters, 1):
        first_no = chapters.number_of(history[p.lo])
        last_no = chapters.number_of(history[p.hi])
        title = p.row.get("title") or ""
        gist = _chapter_gist(p, sums, history)
        ch_n = len(chunks_map.get(p.row["id"]) or [])
        ch_part = f", чанков: {ch_n}" if ch_n else ""
        c_lines.append(f"C{idx}: Глава {num} (№{first_no}–{last_no}{ch_part})" + (f" «{title}»" if title else "") +
                       (f" — {gist}" if gist else ""))
    f_lines = [
        f"F{idx}: {f['name']}" + (f" ({', '.join(f['aliases'])})" if f.get("aliases") else "")
        for idx, f in enumerate(active_faces, 1)
    ]
    t_lines = [
        f"T{idx}: [{row['kind']}] «{' '.join((row['quote'] or '').split())[:90]}»"
        for idx, (row, _) in enumerate(active_threads, 1)
    ]

    clients = work.Clients(api, chat_id, background=False)
    budget = clients.input_budget("recall")
    convo = prompts.recall_messages(
        recent, c_lines, f_lines, t_lines,
        speaker=speaker_name, local_hints=local_hints, max_tokens=budget,
    )
    trace: list[str] = []
    read_ranges: list[tuple[int, int]] = []
    value: dict[str, Any] = {}

    def _run_tool(call: dict[str, Any]) -> str:
        tool = str(call.get("tool") or "").strip().lower()
        if tool == "search_memory":
            q = str(call.get("query") or "").strip()
            trace.append(f"search_memory({q[:40]})")
            diaglog.info(api, "recall", "tool", f"Инструмент search_memory(«{q[:60]}»)", chat_id=chat_id)
            return _local_search_tool(q, live_chapters, sums, chunks_map, history, allowed_indices)

        if tool == "read_chapter":
            idx = _index_num(call.get("chapter"), len(live_chapters))
            if idx is None:
                return "read_chapter: unknown chapter code"
            num, p = live_chapters[idx - 1]
            cid = p.row["id"]
            trace.append(f"read_chapter(Гл.{num})")
            diaglog.info(api, "recall", "tool", f"Инструмент read_chapter(Гл.{num})", chat_id=chat_id)
            summary_txt = (sums.get(cid) or {}).get("text") or _chapter_gist(p, sums, history) or "(пересказа нет)"
            saved = chunks_map.get(cid) or []
            if saved:
                ch_index = "\n".join(
                    f"  - Чанк {ch['idx']} (сообщения №{ch['first_no']}–№{ch['last_no']}, {ch['msg_count']} сообщ.)"
                    for ch in saved
                )
            else:
                ch_index = f"  (чанков нет; диапазон главы: №{chapters.number_of(history[p.lo])}–№{chapters.number_of(history[p.hi])})"
            return f"[read_chapter C{idx} / Глава {num}]\nСклейка (пересказ):\n{summary_txt}\n\nЧанки главы:\n{ch_index}"

        if tool == "read_chunks":
            idx = _index_num(call.get("chapter"), len(live_chapters))
            if idx is None:
                return "read_chunks: unknown chapter code"
            num, p = live_chapters[idx - 1]
            saved = chunks_map.get(p.row["id"]) or []
            raw_list = call.get("chunks") or []
            wanted = [n for n in (_as_int(x) for x in raw_list) if n is not None]
            picked = [ch for ch in saved if not wanted or ch["idx"] in wanted]
            idxs_str = ",".join(f"#{ch['idx']}" for ch in picked) or "all"
            trace.append(f"read_chunks(Гл.{num}: {idxs_str})")
            diaglog.info(api, "recall", "tool", f"Инструмент read_chunks(Гл.{num}: {idxs_str})", chat_id=chat_id)
            if not picked:
                return f"[read_chunks C{idx} / Глава {num}]: нет сохранённых чанков."
            blocks = [
                f"Чанк {ch['idx']} [ссылка на исходные сообщения: №{ch['first_no']}–№{ch['last_no']}]:\n{ch['text']}"
                for ch in picked
            ]
            return f"[read_chunks C{idx} / Глава {num}]\n" + prompts.shorten("\n\n".join(blocks), RECALL_CHUNK_TOKENS)

        if tool == "read_messages":
            lo = _as_int(call.get("from_no"))
            hi = _as_int(call.get("to_no"))
            if lo is None or hi is None:
                return "read_messages: need from_no and to_no"
            if hi < lo:
                lo, hi = hi, lo
            trace.append(f"read_messages(№{lo}–№{hi})")
            diaglog.info(api, "recall", "tool", f"Инструмент read_messages(№{lo}–№{hi})", chat_id=chat_id)
            picked = [
                history[i] for i in sorted(allowed_indices)
                if 0 <= i < len(history) and pieces.eligible(history[i]) and lo <= chapters.number_of(history[i]) <= hi
            ]
            if not picked:
                return f"[read_messages №{lo}–№{hi}]: нет доступных сообщений в этом диапазоне."
            read_ranges.append((lo, hi))
            lines = prompts.thread_lines(picked, "Пользователь", max_tokens=RECALL_MSG_TOKENS)
            return f"[read_messages №{lo}–№{hi}]\n" + "\n".join(lines)

        return f"Unknown tool: {tool}"

    try:
        llm = clients.get("recall")
        for step in range(MAX_RECALL_STEPS):
            value = await asyncio.wait_for(
                llm.generate_json(convo, schema=prompts.RECALL_SCHEMA, temperature=0),
                timeout=RECALL_TIMEOUT,
            )
            calls = [c for c in (value.get("calls") or []) if isinstance(c, dict)]
            if not calls or value.get("done") is True or step == MAX_RECALL_STEPS - 1:
                break
            results = [_run_tool(c) for c in calls[:3]]
            convo = [
                *convo,
                ChatMessage("assistant", json.dumps(value, ensure_ascii=False)),
                ChatMessage(
                    "user",
                    "\n\n".join(results)
                    + "\n\nDecide next: call another tool (`done: false`) to dig deeper, or finish (`done: true`) "
                    "with a concise `brief` and/or `chapters`, `faces`, `threads`.",
                ),
            ]
    except (PluginRefused, ProviderError, StructuredOutputError, AppError, asyncio.TimeoutError) as exc:
        msg = str(exc).strip()[:160] or exc.__class__.__name__
        log.debug("Memory active recall skipped for chat %s: %s", chat_id, msg)
        diaglog.warn(api, "recall", "err", f"Active recall пропущен: {msg}", chat_id=chat_id, error=msg)
        return {**empty, "error": msg, "trace": trace, "reason": reason, "local_hints": local_hints}
    except Exception as exc:  # noqa: BLE001 - recall must never block chat reply
        msg = str(exc).strip()[:160] or exc.__class__.__name__
        log.warning("Memory active recall error for chat %s: %s", chat_id, msg)
        diaglog.warn(api, "recall", "err", f"Active recall ошибка: {msg}", chat_id=chat_id, error=msg)
        return {**empty, "error": msg, "trace": trace, "reason": reason, "local_hints": local_hints}

    blocks: list[str] = []
    labels: list[str] = []
    chapter_ids: set[str] = set()

    brief = str(value.get("brief") or "").strip()
    if brief:
        blocks.append(f"Краткая сводка фактов:\n{brief}")
        labels.append("факты")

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
        mode_sel = str(item.get("mode") or "summary").strip().lower()
        if mode_sel == "messages":
            lo = _as_int(item.get("from_no")) or chapters.number_of(history[p.lo])
            hi = _as_int(item.get("to_no")) or chapters.number_of(history[p.hi])
            if hi < lo:
                lo, hi = hi, lo
            picked = [
                history[i] for i in sorted(allowed_indices)
                if p.lo <= i <= p.hi and pieces.eligible(history[i]) and lo <= chapters.number_of(history[i]) <= hi
            ]
            if picked:
                lines = prompts.thread_lines(picked, "Пользователь", max_tokens=RECALL_MSG_TOKENS)
                blocks.append(f"Глава {num}, точные сообщения №{lo}–№{hi}:\n" + "\n".join(lines))
                labels.append(f"Гл.{num} №{lo}–{hi}")
                chapter_ids.add(cid)
                continue
        elif mode_sel == "chunks":
            saved = chunks_map.get(cid) or []
            wanted = [n for n in (_as_int(x) for x in (item.get("chunks") or [])) if n is not None]
            picked_ch = [ch for ch in saved if not wanted or ch["idx"] in wanted]
            if picked_ch:
                idxs = ",".join(f"#{ch['idx']}" for ch in picked_ch)
                ch_text = "\n\n".join(f"Чанк {ch['idx']} (№{ch['first_no']}–№{ch['last_no']}): {ch['text']}" for ch in picked_ch)
                blocks.append(f"Глава {num}, чанки {idxs}:\n{ch_text}")
                labels.append(f"Гл.{num} {idxs}")
                chapter_ids.add(cid)
                continue
        summary_txt = (sums.get(cid) or {}).get("text", "").strip() or _chapter_gist(p, sums, history)
        if summary_txt:
            title = p.row.get("title") or ""
            head = f"Глава {num}" + (f" «{title}»" if title else "")
            blocks.append(f"{head}:\n{summary_txt}")
            labels.append(f"Гл.{num}")
            chapter_ids.add(cid)

    if not blocks and read_ranges:
        for lo, hi in read_ranges[:2]:
            picked = [
                history[i] for i in sorted(allowed_indices)
                if 0 <= i < len(history) and pieces.eligible(history[i]) and lo <= chapters.number_of(history[i]) <= hi
            ]
            if picked:
                lines = prompts.thread_lines(picked, "Пользователь", max_tokens=RECALL_MSG_TOKENS)
                blocks.append(f"Точные сообщения №{lo}–№{hi}:\n" + "\n".join(lines))
                labels.append(f"№{lo}–{hi}")

    extra = _frame_recalled_extra(blocks, "Вспомнено: " + (", ".join(labels) or "память"), depth)
    extras = [extra] if extra is not None else []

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

    if not dry_run and history:
        _SCENE_CACHE[cache_key] = {
            "tip_id": tip_id,
            "tip_key": tip_key,
            "hist_len": len(history),
            "mode": mode,
            "depth": depth,
            "used": True,
            "left": sticky_turns,
            "extras": list(extras),
            "chapter_ids": set(chapter_ids),
            "face_ids": set(face_ids),
            "thread_ids": set(thread_ids),
            "trace": list(trace),
            "brief": brief,
        }

    if trace or extras:
        diaglog.info(api, "recall", "done", f"Recall завершён: блоков={len(extras)} (depth={depth})",
                     chat_id=chat_id, reason=reason, trace=" -> ".join(trace))
    return {
        "extras": extras,
        "chapter_ids": chapter_ids,
        "face_ids": face_ids,
        "thread_ids": thread_ids,
        "used": True,
        "error": "",
        "trace": trace,
        "reason": reason,
        "brief": brief,
        "local_hints": local_hints,
    }


async def test_query(api: Any, cache: store.VectorCache, chat_id: str, query: str) -> dict[str, Any]:
    """Dry-run recall test for UI («Проверить вспоминание») without sending any message to the chat."""
    q = (query or "").strip()
    if not q:
        raise AppError("Введите тестовый вопрос", code="bad_request")
    db = api.ctx.db
    path = api.ctx.chats.active_path(chat_id)
    synthetic = [*path, {"id": "__recall_test__", "role": "user", "name": "Пользователь",
                         "content": q, "depth": len(path), "exclude_from_prompt": False}]
    placed = [p for p in chapters.placed(store.chapter_rows(db, chat_id), path) if p.row["state"] != "deleted"]
    sums = store.current_summaries(db, chat_id)
    members = {m["character_id"] for m in api.ctx.members.list(chat_id)}
    active_faces, _ = faces.eligible(api.ctx, chat_id, members) if faces.faces_on(api.settings) else ([], set())
    active_threads = [
        (r, s) for r, s in threads.on_branch(db, chat_id, {m["id"] for m in path}, quests=threads.quests_on(api.settings))
        if threads.status_of(s) not in ("kept", "dropped")
    ] if threads.threads_on(api.settings) else []
    fake_job = type("TestJob", (), {"chat": {"id": chat_id}, "meaning": None})()
    live_chapters = [(num, p) for num, p in enumerate(placed, 1)]
    chunks_map = store.chunks_by_chapter(db, chat_id)
    _, _, would_trigger, trigger_reason = _local_presearch(
        api, cache, fake_job, synthetic, live_chapters, sums, chunks_map, active_faces, active_threads, [q],
    )
    res = await active_recall(
        api, fake_job, synthetic, placed, sums, active_faces, active_threads, [q],
        cache=cache, speaker_id="", speaker_name="", force=True, dry_run=True,
    )
    return {
        "triggered": would_trigger,
        "reason": trigger_reason,
        "local_hints": res.get("local_hints") or [],
        "trace": res.get("trace") or [],
        "brief": res.get("brief") or "",
        "extras": [{"label": e.label, "text": e.text, "depth": e.depth, "tokens": estimate_tokens(e.text)}
                   for e in res.get("extras") or []],
        "error": res.get("error") or "",
    }
