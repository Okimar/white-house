"""Summaries of chapters and «Сюжет до сих пор»: budget-safe, chunked for long scenes, bounded retries.

Todo-driven like the rest of the job: every pass asks "which chapter needs a summary?" and "is the plot up to date?",
so a cancelled step (a reply started), a crash or a restart loses nothing. A result is kept only after its request
returned.

Long chapters or proxies with smaller turn budgets automatically use sequential map-reduce chunking (each chunk
within budget -> merged into {title, gist, summary}), and any 400 prompt-too-long / token-budget error halves the
input budget and retries cleanly instead of looping forever (`MAX_TRIES = 5`).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from tavern.core.llm import StructuredOutputError, is_context_overflow
from tavern.core.prompt import estimate_tokens
from tavern.errors import AppError
from tavern.providers.base import ProviderError

from . import chapters, prompts, store

BACKOFF_BASE = 120.0  # seconds before the second try; doubles each time
BACKOFF_CAP = 6 * 3600.0
MAX_TRIES = 5  # auto-retries stop here until the user clicks «Пересказать заново»
PLOT_BATCH_TOKENS = 6000  # summaries folded into the plot in one request, at most (from scratch)


class Refused(AppError):
    """The model's text was not usable twice in a row (wrong language, empty, far too long)."""

    code = "memory_refused"


def retry_delay(tries: int) -> float:
    return min(BACKOFF_BASE * 2 ** max(0, tries - 1), BACKOFF_CAP)


def _seconds_since(stamp: str, now: datetime) -> float:
    try:
        then = datetime.fromisoformat(stamp)
    except ValueError:
        return float("inf")
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (now - then).total_seconds()


def retry_in(row: dict[str, Any], now: datetime) -> float:
    """Seconds until a failed chapter may be tried again (0 when it may, or when it did not fail)."""
    if not row.get("failed_at"):
        return 0.0
    return max(0.0, retry_delay(int(row.get("tries") or 1)) - _seconds_since(row["failed_at"], now))


def next_chapter(rows: list[chapters.Placed], summaries: dict[str, dict[str, Any]], *, auto: bool, auto_stale: bool,
                 forced: set[str], now: datetime) -> tuple[chapters.Placed | None, float | None]:
    """(the chapter to summarize now, or None; seconds until the nearest failed chapter may be retried, or None)."""
    wait: float | None = None
    for p in rows:
        row = p.row
        if row["state"] == "deleted":
            continue
        summary = summaries.get(row["id"])
        if summary is not None and summary["locked"]:
            continue
        if row["id"] in forced:
            return p, wait
        if not auto:
            continue
        if row["state"] == "raw":
            return p, wait
        if row["state"] == "failed":
            if int(row.get("tries") or 0) >= MAX_TRIES:
                continue
            left = retry_in(row, now)
            if left <= 0:
                return p, wait
            wait = left if wait is None else min(wait, left)
        elif row["state"] == "stale" and auto_stale:
            return p, wait
    return None, wait


def chapter_messages(path: list[dict[str, Any]], p: chapters.Placed) -> list[dict[str, Any]]:
    return chapters.eligible_in(path, p.lo, p.hi)


def previous_summary(rows: list[chapters.Placed], summaries: dict[str, dict[str, Any]], p: chapters.Placed) -> str:
    """The summary of the closest earlier chapter that has one (context for the next, not to be retold)."""
    for q in reversed([q for q in rows if q.hi < p.lo and q.row["state"] != "deleted"]):
        if q.row["id"] in summaries:
            return summaries[q.row["id"]]["text"]
    return ""


async def ask(llm: Any, build: Callable[[str], tuple[list[Any], str]], schema: dict[str, Any], key: str,
              target: int) -> dict[str, Any]:
    """One request, one more with a note when the text is refused (`prompts.problem`)."""
    note = ""
    for _ in range(2):
        messages, source = build(note)
        value = await llm.generate_json(messages, schema=schema)
        note = prompts.problem(str(value.get(key) or ""), source, target)
        if not note:
            return value
    raise Refused(f"Модель дважды ответила неподходяще: {note}")


async def ask_with_shrink(llm: Any, build: Callable[[str, int], tuple[list[Any], str]], schema: dict[str, Any],
                          key: str, target: int, budget: int,
                          on_shrink: Callable[[int], None] | None = None) -> dict[str, Any]:
    """Run `ask(...)` and halve `budget` up to 5 times if the provider rejects the prompt as too long."""
    current = max(prompts.EMERGENCY_MIN_TOKENS, int(budget or prompts.MAX_INPUT_TOKENS))
    for attempt in range(6):
        try:
            return await ask(llm, lambda note, b=current: build(note, b), schema, key, target)
        except ProviderError as exc:
            if not is_context_overflow(exc) or attempt == 5 or current <= prompts.EMERGENCY_MIN_TOKENS:
                raise
            current = max(prompts.EMERGENCY_MIN_TOKENS, current // 2)
            if on_shrink is not None:
                on_shrink(current)
    raise AssertionError("unreachable")


def _split_chunks(messages: list[dict[str, Any]], chunk_budget: int) -> list[list[dict[str, Any]]]:
    """Split `messages` into sequential chunks, each roughly within `chunk_budget` tokens."""
    chunks: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    used = 0
    for m in messages:
        cost = estimate_tokens(m.get("content") or "") + 16
        if cur and used + cost > chunk_budget:
            chunks.append(cur)
            cur, used = [], 0
        cur.append(m)
        used += cost
    if cur:
        chunks.append(cur)
    return chunks


async def summarize(llm: Any, path: list[dict[str, Any]], p: chapters.Placed, previous: str, target: int,
                    *, budget: int = prompts.MAX_INPUT_TOKENS,
                    on_shrink: Callable[[int], None] | None = None,
                    on_progress: Callable[[str], None] | None = None) -> dict[str, str]:
    """One chapter's summary: {"title", "gist", "summary"}. Uses chunked map-reduce for long chapters or 400 overflows."""
    messages = chapter_messages(path, p)
    effective = max(prompts.EMERGENCY_MIN_TOKENS, int(budget or prompts.MAX_INPUT_TOKENS))
    total_tokens = sum(estimate_tokens(m.get("content") or "") + 12 for m in messages)

    def _note_shrink(new_b: int) -> None:
        nonlocal effective
        effective = min(effective, new_b)
        if on_progress is not None:
            on_progress(f"сжатие бюджета до {new_b} т.")
        if on_shrink is not None:
            on_shrink(new_b)

    async def single_pass(pass_budget: int) -> dict[str, Any]:
        value = await ask_with_shrink(
            llm,
            lambda note, b: prompts.summary_messages(messages, previous, target, note, max_tokens=b),
            prompts.SUMMARY_SCHEMA, "summary", target, pass_budget, on_shrink=_note_shrink,
        )
        text = str(value["summary"]).strip()
        gist = str(value.get("gist") or "").strip() or prompts.default_gist(text)
        one_chunk = [{
            "idx": 1,
            "first_id": messages[0]["id"],
            "last_id": messages[-1]["id"],
            "first_no": chapters.number_of(messages[0]),
            "last_no": chapters.number_of(messages[-1]),
            "msg_count": len(messages),
            "text": text,
        }] if messages else []
        return {"title": str(value.get("title") or "").strip(), "gist": gist[:240], "summary": text, "chunks": one_chunk}

    if total_tokens <= int(effective * 0.72) or len(messages) <= 2:
        try:
            return await single_pass(effective)
        except ProviderError as exc:
            if not is_context_overflow(exc) or len(messages) <= 1:
                raise
            # Even halved budget overflowed on a dense chapter: fall through to sequential chunking
            effective = max(prompts.EMERGENCY_MIN_TOKENS, effective // 2)
            _note_shrink(effective)

    chunks = _split_chunks(messages, max(350, int(effective * 0.50)))
    if len(chunks) <= 1 and len(messages) > 1:
        mid = len(messages) // 2
        chunks = [messages[:mid], messages[mid:]]
    if len(chunks) <= 1:
        return await single_pass(effective)

    notes: list[str] = []
    saved_chunks: list[dict[str, Any]] = []
    queue: list[list[dict[str, Any]]] = list(chunks)
    done_idx = 0
    while queue:
        chunk = queue.pop(0)
        total_est = done_idx + 1 + len(queue)
        if on_progress is not None:
            on_progress(f"чанк {done_idx + 1}/{total_est} (бюджет {effective} т.)")
        try:
            val = await ask_with_shrink(
                llm,
                lambda note, b, c=chunk, i=done_idx + 1, n=total_est: prompts.chunk_summary_messages(
                    c, i, n, max_tokens=b, note=note),
                prompts.CHUNK_SCHEMA, "notes", 400, effective, on_shrink=_note_shrink,
            )
        except ProviderError as exc:
            if is_context_overflow(exc) and len(chunk) > 1:
                mid = len(chunk) // 2
                effective = max(prompts.EMERGENCY_MIN_TOKENS, effective // 2)
                _note_shrink(effective)
                queue = [chunk[:mid], chunk[mid:], *queue]
                continue
            raise
        note_text = str(val["notes"]).strip()
        notes.append(note_text)
        saved_chunks.append({
            "idx": done_idx + 1,
            "first_id": chunk[0]["id"],
            "last_id": chunk[-1]["id"],
            "first_no": chapters.number_of(chunk[0]),
            "last_no": chapters.number_of(chunk[-1]),
            "msg_count": len(chunk),
            "text": note_text,
        })
        done_idx += 1

    if on_progress is not None:
        on_progress(f"склейка {len(notes)} чанков")
    merged = await ask_with_shrink(
        llm,
        lambda note, b: prompts.merge_chunk_summaries_messages(notes, previous, target, note, max_tokens=b),
        prompts.SUMMARY_SCHEMA, "summary", target, effective, on_shrink=_note_shrink,
    )
    text = str(merged["summary"]).strip()
    gist = str(merged.get("gist") or "").strip() or prompts.default_gist(text)
    return {"title": str(merged.get("title") or "").strip(), "gist": gist[:240], "summary": text, "chunks": saved_chunks}


FAILURES = (AppError, ProviderError, StructuredOutputError)


def failure_text(exc: Exception) -> str:
    return getattr(exc, "message", None) or str(exc) or type(exc).__name__


# -- the plot --------------------------------------------------------------------------------------


def summarized_chapters(rows: list[chapters.Placed], summaries: dict[str, dict[str, Any]],
                        ) -> list[tuple[chapters.Placed, dict[str, Any]]]:
    """Chapters of the branch (not deleted) that have a summary, in story order."""
    return [(p, summaries[p.row["id"]]) for p in rows if p.row["state"] != "deleted" and p.row["id"] in summaries]


def plot_state(rows: list[chapters.Placed], summaries: dict[str, dict[str, Any]], plot: dict[str, Any] | None,
               ) -> tuple[str, list[str]]:
    """What the plot needs: ("none", []) nothing to tell yet, ("fresh", ids) up to date, ("append", new ids) the old
    plot plus these summaries, ("rebuild", all ids) from the summaries alone. A locked plot is always «fresh»."""
    items = summarized_chapters(rows, summaries)
    ids = [s["id"] for _, s in items]
    if not ids:
        return "none", []
    if plot is None:
        return "rebuild", ids
    if plot["locked"]:
        return "fresh", ids
    covered = json.loads(plot["made_from"] or "[]")
    if covered == ids:
        return "fresh", ids
    if ids[:len(covered)] == covered and covered:
        return "append", ids[len(covered):]
    return "rebuild", ids


def heading(rows: list[chapters.Placed], p: chapters.Placed) -> str:
    number = [q for q in rows if q.row["state"] != "deleted"].index(p) + 1
    title = p.row["title"]
    return f"Chapter {number}" + (f": {title}" if title else "")


def batches(items: list[tuple[str, str]], limit: int = PLOT_BATCH_TOKENS) -> list[list[tuple[str, str]]]:
    """(heading, text) pairs in groups of about `limit` tokens (one request each when folded from scratch)."""
    out: list[list[tuple[str, str]]] = []
    current: list[tuple[str, str]] = []
    used = 0
    for head, text in items:
        cost = estimate_tokens(text)
        if current and used + cost > limit:
            out.append(current)
            current, used = [], 0
        current.append((head, text))
        used += cost
    if current:
        out.append(current)
    return out


async def build_plot(llm: Any, old: str, items: list[tuple[str, str]],
                     *, budget: int = prompts.MAX_INPUT_TOKENS) -> str:
    """The plot from `old` (may be '') and the summaries `items` (heading, text). Folds in batches when many."""
    plot = old
    batch_limit = min(PLOT_BATCH_TOKENS, max(800, int((budget or prompts.MAX_INPUT_TOKENS) * 0.55)))
    for group in batches(items, limit=batch_limit):
        value = await ask_with_shrink(
            llm,
            lambda note, b, base=plot, part=group: prompts.plot_messages(base, part, note, max_tokens=b),
            prompts.PLOT_SCHEMA, "plot", prompts.PLOT_MAX_TOKENS, budget,
        )
        plot = str(value["plot"]).strip()
    return plot
