"""The memory's background job for one chat (core/background.py): keep pieces right, vectorize, cut chapters,
summarize, build plot, faces, development layers, and threads.

Todo-driven: every pass asks the tables "what is next?", so a restart, crash, rate limit, or user request that
cancelled a step loses nothing.

Key v2 fixes:
  * Per-chat provider & model override (`p_memory_chats.settings`) with fallback to global plugin settings.
  * Adaptive input token budget (`Clients.input_budget`) derived from connection `max_context_tokens`, `token_ratio`,
    and plugin `max_input_tokens`.
  * Embedding errors never block chaptering, summaries, development, threads, or faces: a failed `api.embed()` logs a
    note and the pipeline continues in keyword/model mode.
  * `faces` exclusion uses only main characters and user persona (never lorebook entry titles).
  * Documents pipeline removed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from array import array
from datetime import datetime, timezone
from typing import Any

from tavern.core.llm import StructuredOutputError, is_context_overflow
from tavern.core.prompt import estimate_tokens
from tavern.errors import AppError, NotFound
from tavern.plugins.manager import PluginRefused
from tavern.providers.base import ProviderError
from tavern.services import cast, embeddings, lorebooks
from tavern.util.ids import now_iso

from . import borders, chapters, diaglog, faces, layers, pieces, prompts, store, summaries, threads

log = logging.getLogger(__name__)

JUDGE_QUIET = 4  # messages that must arrive before the model is asked again about the same open part


def summary_items(db: Any, chat_id: str, path: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    """The summaries of the branch's chapters as (vector id «s:<chapter id>», text, hash): they get vectors too."""
    sums = store.current_summaries(db, chat_id)
    rows = chapters.placed(store.chapter_rows(db, chat_id), path)
    return [("s:" + p.row["id"], sums[p.row["id"]]["text"], pieces.text_hash(sums[p.row["id"]]["text"]))
            for p in rows if p.row["state"] != "deleted" and p.row["id"] in sums]


def chunk_items(db: Any, chat_id: str, path: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    """Saved per-chapter summary chunks as (vector id «k:<chunk id>», text, hash) for semantic chunk pre-search."""
    live_ids = {p.row["id"] for p in chapters.placed(store.chapter_rows(db, chat_id), path) if p.row["state"] != "deleted"}
    if not live_ids:
        return []
    return [("k:" + ch["id"], ch["text"], pieces.text_hash(ch["text"]))
            for ch in store.chapter_chunks(db, chat_id)
            if ch["chapter_id"] in live_ids and ch["text"].strip()]


def todo_list(db: Any, chat_id: str, path: list[dict[str, Any]], model: str,
              extra: list[tuple[str, str, str]] | None = None) -> tuple[list[tuple[str, str, str]], int]:
    """(items needing a vector as (id, text, hash), total vectorizable items on the active branch)."""
    latest = pieces.latest_ids(path)
    rows = {(p["message_id"], p["part"]): p for p in store.pieces(db, chat_id)}
    stored = store.current_vector_ids(db, chat_id, model)
    todo: list[tuple[str, str, str]] = []
    total = 0
    for spec in pieces.specs([m for m in path if m["id"] not in latest]):
        piece = rows.get((spec.message_id, spec.part))
        if piece is None:
            continue
        total += 1
        if stored.get(piece["id"]) != spec.hash:
            todo.append((piece["id"], spec.text, spec.hash))
    for item_id, text, digest in [*summary_items(db, chat_id, path), *(extra or [])]:
        total += 1
        if stored.get(item_id) != digest:
            todo.append((item_id, text, digest))
    return todo, total


def message_vectors(db: Any, cache: store.VectorCache, chat_id: str, model: str,
                    window: list[dict[str, Any]]) -> list[array | None]:
    """One vector per message: the mean of its pieces' current vectors (None where there is none)."""
    if not model:
        return [None] * len(window)
    vectors = cache.get(db, chat_id, model)
    by_message: dict[str, list[array]] = {}
    for piece in store.pieces(db, chat_id):
        stored = vectors.get(piece["id"])
        if stored is not None and stored[0] == piece["hash"]:
            by_message.setdefault(piece["message_id"], []).append(stored[1])
    out: list[array | None] = []
    for message in window:
        found = by_message.get(message["id"])
        out.append(borders._mean_vector(list(found)) if found else None)  # type: ignore[arg-type]
    return out


def known_names(api: Any, chat_id: str) -> frozenset[str]:
    """Names that tell who is on stage: the chat's members and the entries of the lorebooks working in the chat."""
    ctx = api.ctx
    members = ctx.members.list(chat_id)
    names = [m["name"] for m in members]
    try:
        book_ids = lorebooks.active_books(ctx, chat_id, [m["character_id"] for m in members])
        if book_ids:
            names.extend(b["title"] for blocks in ctx.blocks.for_owners(book_ids).values() for b in blocks
                         if b.get("title"))
    except NotFound:
        pass
    return borders.known_stems(names)


def member_stems(api: Any, chat_id: str) -> frozenset[str]:
    """Stems of ONLY real chat members and the user's persona (used to exclude main chars from side-char Faces)."""
    ctx = api.ctx
    names = [m["name"] for m in ctx.members.list(chat_id)]
    names.append(cast.user_name(ctx, chat_id))
    return borders.known_stems(names)


def resolve_model_target(api: Any, chat_id: str | None) -> tuple[str, str]:
    """(connection_id, model_name) checking per-chat memory override first, then global plugin settings."""
    settings = api.settings
    global_conn = str(settings.get("memory_connection") or "")
    global_model = str(settings.get("memory_model_name") or "").strip()
    if chat_id:
        cs = store.chat_settings(api.ctx.db, chat_id)
        chat_conn = str(cs.get("memory_connection") or "")
        chat_model = str(cs.get("memory_model_name") or "").strip()
        if chat_conn or chat_model:
            return (chat_conn or global_conn), chat_model
    return global_conn, global_model


def models_allowed(api: Any) -> bool:
    """True when the user granted Memory++ permission to call models in Settings -> Plugins."""
    try:
        row = api.ctx.plugin_repo.get(api.id) or {}
        return bool((row.get("access") or {}).get("models"))
    except Exception:  # noqa: BLE001
        return False


_LEARNED_CAP: dict[tuple[str, str], int] = {}


class _LoggedLLM:
    """Thin proxy around `LLMClient` that times and logs every Memory++ model call & updates live activity."""

    def __init__(self, inner: Any, api: Any, chat_id: str | None, role: str, model: str, connection: str) -> None:
        self._inner = inner
        self._api = api
        self._chat_id = chat_id or ""
        self._role = role
        self._model = model
        self._connection = connection

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def _timed(self, method_name: str, messages: Any, *args: Any, **kwargs: Any) -> Any:
        est = sum(estimate_tokens(getattr(m, "content", "")) for m in (messages or []))
        if self._chat_id:
            diaglog.set_activity(
                self._api, self._chat_id, model=self._model, connection=self._connection,
                est_tokens=est, request_started_at=now_iso(), only_if_active=True,
            )
        diaglog.info(
            self._api, "llm", "req", f"Запрос к модели ({self._role})",
            chat_id=self._chat_id, role=self._role, model=self._model, connection=self._connection,
            messages=len(messages or []), est_tokens=est,
        )
        t0 = time.monotonic()
        try:
            res = await getattr(self._inner, method_name)(messages, *args, **kwargs)
        except asyncio.CancelledError:
            ms = int((time.monotonic() - t0) * 1000)
            if self._chat_id:
                diaglog.set_activity(self._api, self._chat_id, clear_request=True, only_if_active=True)
            diaglog.warn(self._api, "llm", "cancelled", f"Запрос отменён ({self._role})",
                         chat_id=self._chat_id, role=self._role, model=self._model, duration_ms=ms)
            raise
        except Exception as exc:  # noqa: BLE001
            ms = int((time.monotonic() - t0) * 1000)
            if self._chat_id:
                diaglog.set_activity(self._api, self._chat_id, clear_request=True, only_if_active=True)
            err_text = summaries.failure_text(exc)
            diaglog.error(
                self._api, "llm", "err", f"Ошибка модели ({self._role}): {err_text}",
                chat_id=self._chat_id, role=self._role, model=self._model, duration_ms=ms, est_tokens=est,
                status=getattr(exc, "upstream_status", None), reason=getattr(exc, "reason", ""),
                overflow=is_context_overflow(exc), error=err_text,
            )
            raise
        ms = int((time.monotonic() - t0) * 1000)
        if self._chat_id:
            diaglog.set_activity(self._api, self._chat_id, clear_request=True, only_if_active=True)
        diaglog.info(
            self._api, "llm", "ok", f"Ответ модели получен ({self._role})",
            chat_id=self._chat_id, role=self._role, model=self._model, duration_ms=ms, est_tokens=est,
        )
        return res

    async def generate_json(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        return await self._timed("generate_json", messages, *args, **kwargs)

    async def generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        return await self._timed("generate", messages, *args, **kwargs)


class Clients:
    """The run's model clients, one per (connection, model), with per-chat override & adaptive input budget."""

    def __init__(self, api: Any, chat_id: str | None, job: Any = None, *, background: bool = True) -> None:
        self.api, self.chat_id, self.job = api, chat_id, job
        self.background = background
        self._made: dict[tuple[str, str], Any] = {}

    def which(self, role: str) -> tuple[str, str]:
        if role == "recall" and str(self.api.settings.get("recall_model_source") or "memory") == "chat":
            return "", ""
        return resolve_model_target(self.api, self.chat_id)

    def input_budget(self, role: str) -> int:
        """Safe input token limit for this role's model/proxy, including runtime learned caps."""
        configured = int(self.api.settings.get("max_input_tokens") or prompts.MAX_INPUT_TOKENS)
        key = self.which(role)
        conn_id, model = key
        info = self.api.connection_info(conn_id, model, self.chat_id)
        window = int(info.get("max_context_tokens") or 0)
        if window <= 0:
            budget = max(prompts.EMERGENCY_MIN_TOKENS, configured)
        else:
            reply = min(int(info.get("max_tokens") or 0), window // 2)
            ratio = max(0.5, float(info.get("token_ratio") or 1.0))
            safe = int(((window - reply) / ratio) * 0.7)
            budget = max(prompts.EMERGENCY_MIN_TOKENS, min(configured, safe))
        learned = _LEARNED_CAP.get(key)
        if learned is not None:
            budget = max(prompts.EMERGENCY_MIN_TOKENS, min(budget, learned))
        return budget

    def note_budget(self, role: str, safe_budget: int) -> None:
        """Remember a smaller working token cap after a 400 overflow so subsequent chapters skip retries."""
        key = self.which(role)
        safe = max(prompts.EMERGENCY_MIN_TOKENS, int(safe_budget))
        prev = _LEARNED_CAP.get(key)
        _LEARNED_CAP[key] = min(prev, safe) if prev is not None else safe
        if prev is None or safe < prev:
            diaglog.warn(
                self.api, "llm", "cap_learned", f"Запомнен безопасный лимит входа: {safe} т. ({role})",
                chat_id=self.chat_id or "", role=role, budget=safe, model=key[1],
            )

    def get(self, role: str) -> Any:
        key = self.which(role)
        if key not in self._made:
            def waiting(on: bool) -> None:
                if self.job is not None:
                    self.job.progress(0, 0, "ждёт разрешения" if on else "")

            info = self.api.connection_info(key[0], key[1], self.chat_id)
            defaults: dict[str, Any] = {}
            if info.get("kind") == "anthropic" and not info.get("max_tokens"):
                defaults["max_tokens"] = 2048
            inner = self.api.llm(
                connection_id=key[0], model=key[1], chat_id=self.chat_id,
                background=self.background, on_wait=waiting if self.job is not None else None,
                defaults=defaults or None,
            )
            self._made[key] = _LoggedLLM(
                inner, self.api, self.chat_id, role,
                key[1] or str(info.get("model") or ""),
                str(info.get("name") or key[0] or "default"),
            )
        return self._made[key]


async def judge(api: Any, chat_id: str, window: list[dict[str, Any]], gaps: list[borders.Gap], size: int,
                job: Any, clients: Clients | None = None) -> tuple[str, borders.Cut | None, str]:
    """Ask the small model whether the first scene of the open part is over."""
    storage = api.storage(chat_id)
    asked = storage.get("judge") or {}
    if asked.get("first") == window[0]["id"] and len(window) - int(asked.get("count", 0)) < JUDGE_QUIET:
        return "no", None, ""
    hints = borders.hint_gaps(gaps, borders.min_length(size), len(window) - 1)
    cli = clients or Clients(api, chat_id, job)
    messages = borders.judge_messages(window, hints, max_tokens=cli.input_budget("border"))
    try:
        llm = cli.get("border")
        value = await job.step(lambda: llm.generate_json(messages, schema=borders.JUDGE_SCHEMA))
    except (AppError, ProviderError, StructuredOutputError) as exc:
        message = getattr(exc, "message", None) or str(exc)
        return "error", None, f"модель границ не ответила ({message}): режу по правилам"
    storage.set("judge", {"first": window[0]["id"], "count": len(window)})
    cut = borders.judge_answer(value, window, size)
    return ("cut", cut, "") if cut else ("no", None, "")


async def close_chapter(api: Any, chat_id: str, path: list[dict[str, Any]], cache: store.VectorCache, job: Any,
                        model: str, clients: Clients | None = None) -> tuple[bool, str]:
    """Step 3: close the next chapter of the open part when it should close. Returns (made one, a note)."""
    ctx = api.ctx
    size = max(4, int(api.settings["chapter_size"]))
    rows = chapters.placed(store.chapter_rows(ctx.db, chat_id), path)
    start = chapters.open_start(rows)
    open_part = [m for m in path[start:] if pieces.eligible(m)]
    if len(open_part) <= size:
        return False, ""
    window = open_part[:3 * size + borders.WINDOW]
    note = ""

    async def score() -> tuple[list[borders.Gap], borders.Cut | None]:
        gaps = borders.score_gaps(window, known=known_names(api, chat_id),
                                  vectors=message_vectors(ctx.db, cache, chat_id, model, window))
        return gaps, borders.choose(gaps, len(open_part), size)

    gaps, script = await job.step(score)
    cut, by = script, "script"
    if api.settings.get("border_judge"):
        verdict, judged, note = await judge(api, chat_id, window, gaps, size, job, clients)
        if verdict == "cut":
            cut, by = judged, "model"
        elif verdict == "no":
            cut = script if script is not None and script.forced else None
    if cut is None:
        return False, note
    index = chapters.index_of(path)
    first, last = window[0], window[cut.index - 1]
    span = path[index[first["id"]]:index[last["id"]] + 1]
    me = cast.me(ctx, chat_id)
    row = store.new_chapter(chat_id, first["id"], last["id"], chapters.content_hash(span),
                            chapters.participants(span, me["character_id"] if me else ""), by=by,
                            reason=cut.reason)
    store.put_chapters(ctx.db, [row])
    return True, note


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def summary_step(api: Any, chat_id: str, path: list[dict[str, Any]], job: Any, clients: Clients,
                       ) -> tuple[str, float | None, str]:
    """Step 4: summarize the next chapter that needs it."""
    ctx = api.ctx
    settings = api.settings
    storage = api.storage(chat_id)
    forced = set(storage.get("force", []))
    rows = chapters.placed(store.chapter_rows(ctx.db, chat_id), path)
    sums = store.current_summaries(ctx.db, chat_id)
    live = [p for p in rows if p.row["state"] != "deleted"]
    job.progress(sum(1 for p in live if p.row["id"] in sums), len(live), "пересказы")
    chosen, wait = summaries.next_chapter(rows, sums, auto=bool(settings.get("summaries")),
                                          auto_stale=bool(settings.get("auto_resummarize")), forced=forced,
                                          now=_now())
    if chosen is None:
        if forced:
            storage.set("force", [])
        return "idle", wait, ""
    row = chosen.row
    chap_no = next((i for i, p in enumerate(live, 1) if p.row["id"] == row["id"]), 0)
    done_n = sum(1 for p in live if p.row["id"] in sums)
    digest = chapters.content_hash(path[chosen.lo:chosen.hi + 1])
    previous = summaries.previous_summary(rows, sums, chosen)
    target = int(settings["summary_tokens"])
    budget = clients.input_budget("summary")
    diaglog.set_activity(
        api, chat_id, stage="summary", chapter_id=row["id"], chapter_no=chap_no,
        chapter_title=row.get("title") or "", detail=f"Глава {chap_no}: пересказ (бюджет {budget} т.)", budget=budget,
    )
    job.progress(done_n, len(live), f"Гл. {chap_no} · пересказ")
    diaglog.info(api, "summary", "start", f"Начат пересказ главы {chap_no}",
                 chat_id=chat_id, chapter_id=row["id"], chapter_no=chap_no, budget=budget)

    def _on_progress(detail: str) -> None:
        diaglog.set_activity(api, chat_id, stage="summary", chapter_id=row["id"], chapter_no=chap_no, detail=detail)
        job.progress(done_n, len(live), f"Гл. {chap_no} · {detail}")
        diaglog.info(api, "summary", "progress", f"Глава {chap_no}: {detail}",
                     chat_id=chat_id, chapter_id=row["id"], chapter_no=chap_no)

    try:
        client = clients.get("summary")
        on_shrink = lambda b: clients.note_budget("summary", b)
        try:
            result = await job.step(lambda: summaries.summarize(
                client, path, chosen, previous, target, budget=budget, on_shrink=on_shrink, on_progress=_on_progress))
        except TypeError:  # tests monkeypatching `summaries.summarize` with older signature
            try:
                result = await job.step(lambda: summaries.summarize(client, path, chosen, previous, target, budget=budget))
            except TypeError:
                result = await job.step(lambda: summaries.summarize(client, path, chosen, previous, target))
    except PluginRefused as exc:
        if forced:
            storage.set("force", [])
        diaglog.warn(api, "summary", "blocked", exc.message, chat_id=chat_id, chapter_id=row["id"], chapter_no=chap_no)
        api.notify("chapters", chat_id=chat_id)
        return "blocked", wait, exc.message
    except ProviderError as exc:
        if exc.upstream_status == 429:
            diaglog.warn(api, "summary", "rate_limit", f"429 лимит запросов на главе {chap_no}, жду",
                         chat_id=chat_id, chapter_id=row["id"], chapter_no=chap_no)
            await job.rate_wait(embeddings.RATE_WAIT)
            return "rate", wait, ""
        res = _failed(ctx, storage, forced, row, exc, wait)
        diaglog.error(api, "summary", "fail", f"Глава {chap_no}: {summaries.failure_text(exc)}",
                      chat_id=chat_id, chapter_id=row["id"], chapter_no=chap_no, error=summaries.failure_text(exc))
        api.notify("chapters", chat_id=chat_id)
        return res
    except AppError as exc:
        if exc.code == "no_connection":
            if forced:
                storage.set("force", [])
            diaglog.warn(api, "summary", "blocked", "нет подключения к модели для пересказов",
                         chat_id=chat_id, chapter_id=row["id"], chapter_no=chap_no)
            api.notify("chapters", chat_id=chat_id)
            return "blocked", wait, "нет подключения к модели для пересказов"
        res = _failed(ctx, storage, forced, row, exc, wait)
        diaglog.error(api, "summary", "fail", f"Глава {chap_no}: {summaries.failure_text(exc)}",
                      chat_id=chat_id, chapter_id=row["id"], chapter_no=chap_no, error=summaries.failure_text(exc))
        api.notify("chapters", chat_id=chat_id)
        return res
    store.put_summary(ctx.db, chat_id, row["id"], result["summary"], digest, by="auto")
    chunks_data = result.get("chunks") or []
    if chunks_data:
        store.replace_chunks(ctx.db, chat_id, row["id"], chunks_data)
    title = row["title"] or result["title"][:120]
    gist = result.get("gist") or row.get("gist") or ""
    store.put_chapters(ctx.db, [{**row, "title": title, "gist": gist[:240], "content_hash": digest,
                                 "state": "summarized", "tries": 0, "error": "", "failed_at": "",
                                 "updated_at": now_iso()}])
    if row["id"] in forced:
        storage.set("force", [i for i in forced if i != row["id"]])
    diaglog.info(api, "summary", "ok", f"Пересказ главы {chap_no} готов: {title}",
                 chat_id=chat_id, chapter_id=row["id"], chapter_no=chap_no, chunks=len(chunks_data))
    api.notify("chapters", chat_id=chat_id)
    return "done", wait, ""


def _failed(ctx: Any, storage: Any, forced: set[str], row: dict[str, Any], exc: Exception,
            wait: float | None) -> tuple[str, float | None, str]:
    """A summary request failed: the chapter stays marked, retried up to MAX_TRIES after backoff."""
    store.mark_failed(ctx.db, row["id"], summaries.failure_text(exc))
    if row["id"] in forced:
        storage.set("force", [i for i in forced if i != row["id"]])
    tries = int(row.get("tries") or 0) + 1
    if tries >= summaries.MAX_TRIES:
        return "done", wait, ""
    left = summaries.retry_delay(tries)
    return "done", left if wait is None else min(wait, left), ""


async def plot_step(api: Any, chat_id: str, path: list[dict[str, Any]], job: Any, clients: Clients,
                    ) -> tuple[str, str]:
    """Step 5: build «Сюжет до сих пор» when it is missing or out of date."""
    ctx = api.ctx
    storage = api.storage(chat_id)
    forced = bool(storage.get("plot_force"))
    if not (api.settings.get("plot") or forced):
        return "idle", ""
    rows = chapters.placed(store.chapter_rows(ctx.db, chat_id), path)
    sums = store.current_summaries(ctx.db, chat_id)
    path_ids = {m["id"] for m in path}
    plot = store.plot_for_path(ctx.db, chat_id, path_ids)
    if forced and plot is not None and plot["locked"]:
        storage.set("plot_force", False)
        forced = False
    kind, ids = summaries.plot_state(rows, sums, plot)
    if forced and kind == "fresh":
        kind = "rebuild"
        ids = [s["id"] for _, s in summaries.summarized_chapters(rows, sums)]
    if kind in ("none", "fresh"):
        if forced:
            storage.set("plot_force", False)
        return "idle", ""
    items = summaries.summarized_chapters(rows, sums)
    all_ids = [s["id"] for _, s in items]
    use = [(summaries.heading(rows, p), s["text"]) for p, s in items if kind == "rebuild" or s["id"] in ids]
    old = plot["text"] if kind == "append" and plot is not None else ""
    budget = clients.input_budget("plot")
    diaglog.set_activity(api, chat_id, stage="plot", detail=f"сборка «Сюжет до сих пор» ({len(use)} глав)", budget=budget)
    job.progress(0, 0, "сюжет")
    try:
        client = clients.get("plot")
        text = await job.step(lambda: summaries.build_plot(client, old, use, budget=budget))
    except PluginRefused as exc:
        return "blocked", exc.message
    except ProviderError as exc:
        if exc.upstream_status == 429:
            await job.rate_wait(embeddings.RATE_WAIT)
            return "rate", ""
        storage.set("plot_force", False)
        return "failed", summaries.failure_text(exc)
    except AppError as exc:
        if exc.code == "no_connection":
            return "blocked", "нет подключения к модели для сюжета"
        storage.set("plot_force", False)
        return "failed", summaries.failure_text(exc)
    store.put_plot(ctx.db, chat_id, text, items[-1][0].row["last_id"], json.dumps(all_ids), by="auto")
    storage.set("plot_force", False)
    api.notify("chapters", chat_id=chat_id)
    return "done", ""


async def run(api: Any, chat_id: str, job: Any, cache: store.VectorCache | None = None) -> float | None:
    """The job's `work`: todo-driven per-chat memory pass."""
    ctx = api.ctx
    cache = cache or store.VectorCache()
    clients = Clients(api, chat_id, job)
    note = ""
    embed_failed = False
    retry: float | None = None
    diaglog.info(api, "job", "start", "Фоновая задача памяти запущена", chat_id=chat_id)
    try:
        while not job.stopped:
            if not store.is_enabled(ctx.db, chat_id):
                return None
            try:
                ctx.chats.get_chat(chat_id)
            except NotFound:
                return None
            path = ctx.chats.active_path(chat_id)
            specs = await asyncio.to_thread(pieces.specs, path)
            store.sync(ctx.db, chat_id, specs, {m["id"] for m in path})
            chapters.refresh(ctx.db, chat_id, path)
            if api.storage(chat_id).get("force"):
                outcome, wait, step_note = await summary_step(api, chat_id, path, job, clients)
                if wait is not None:
                    retry = wait if retry is None else min(retry, wait)
                if outcome in ("done", "rate"):
                    continue
                if outcome == "blocked":
                    note = step_note or note
                    job.progress(0, 0, note)
                    return retry
            model = api.vectors_model()
            total, todo = 0, []
            if model and not embed_failed:
                todo, total = todo_list(
                    ctx.db, chat_id, path, model,
                    chunk_items(ctx.db, chat_id, path)
                    + threads.vector_items(api, chat_id, path)
                    + faces.vector_items(api, chat_id),
                )
            if todo:
                batch = embeddings.batches(todo)[0]
                texts = [text for _, text, _ in batch]
                diaglog.set_activity(api, chat_id, stage="vectors",
                                     detail=f"векторизация {total - len(todo)}/{total} (пакет {len(batch)})")
                try:
                    vectors = await job.step(lambda: api.embed(texts, chat_id=chat_id))
                except ProviderError as exc:
                    if exc.upstream_status == 429:
                        await job.rate_wait(embeddings.RATE_WAIT)
                        continue
                    embed_failed = True
                    note = f"векторы: {summaries.failure_text(exc)}"
                    diaglog.warn(api, "vectors", "fail", note, chat_id=chat_id)
                except AppError as exc:
                    embed_failed = True
                    note = f"векторы: {summaries.failure_text(exc)}"
                    diaglog.warn(api, "vectors", "fail", note, chat_id=chat_id)
                else:
                    if len(vectors) != len(batch):
                        embed_failed = True
                        note = "векторы: сервис вернул меньше векторов"
                        diaglog.warn(api, "vectors", "fail", note, chat_id=chat_id)
                    else:
                        store.save_vectors(ctx.db, chat_id, model, [(piece_id, digest, vector)
                                                                    for (piece_id, _, digest), vector in zip(batch, vectors)])
                        job.progress(total - len(todo) + len(batch), total, "")
                        continue
            made, step_note = await close_chapter(api, chat_id, path, cache, job, model, clients)
            note = step_note or note
            if made:
                job.progress(total, total, "главы")
                continue
            outcome, wait, step_note = await summary_step(api, chat_id, path, job, clients)
            if wait is not None:
                retry = wait if retry is None else min(retry, wait)
            if outcome in ("done", "rate"):
                continue
            if outcome == "blocked":
                note = step_note or note
            else:
                outcome, step_note = await plot_step(api, chat_id, path, job, clients)
                if outcome in ("done", "rate"):
                    continue
                note = step_note or note
                outcome, wait, step_note = await faces.step(api, chat_id, path, job, clients,
                                                            lambda: member_stems(api, chat_id))
                if wait is not None:
                    retry = wait if retry is None else min(retry, wait)
                if outcome in ("done", "rate"):
                    continue
                note = step_note or note
                outcome, wait, step_note = await layers.step(api, chat_id, path, job, clients)
                if wait is not None:
                    retry = wait if retry is None else min(retry, wait)
                if outcome in ("done", "rate"):
                    continue
                note = step_note or note
                outcome, wait, step_note = await threads.step(api, chat_id, path, job, clients)
                if wait is not None:
                    retry = wait if retry is None else min(retry, wait)
                if outcome in ("done", "rate"):
                    continue
                note = step_note or note
            job.progress(total, total, note if note else ("" if model else "нет подключения для векторов"))
            diaglog.info(api, "job", "done", "Фоновая задача завершена", chat_id=chat_id, note=note, retry=retry)
            return retry
        return retry
    except asyncio.CancelledError:
        diaglog.warn(api, "job", "cancelled", "Фоновая задача прервана", chat_id=chat_id)
        raise
    finally:
        diaglog.clear_activity(api, chat_id)
