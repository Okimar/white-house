"""What Memory++ adds to a reply (`chat.before_generate`) and what it records after (`prompt.built`).

v2 flow:
  1. `{{summary}}` macro value from «Сюжет до сих пор».
  2. Unconditional development layers & «Сейчас:» lines (`layers.contribute`).
  3. Always-on `[Оглавление истории]` (`recall.chapter_index`) whenever closed chapters exist — so the model knows
     the whole story timeline even at 200k context where nothing was trimmed.
  4. Optional fast Active Recall (`recall.active_recall`): asks the memory model which chapters (summary OR exact
     verbatim messages), side faces, or open threads matter for this reply.
  5. `threads.contribute` (with `recalled_ids` + free-form categories + `pinned` vows/principles) and `faces.contribute`.
  6. Passive ranked chapter/piece offers when context is trimmed (by `max_context_tokens` OR preset history limit),
     deduplicated against recalled chapters and without double-counting member names in keyword stems.
  7. In `prompt.built` (`record_hits`), saves sticky hits AND a compact `last_inject` diagnostic snapshot so the user
     can inspect what memory actually sent to the model.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from tavern.core.assembly import Extra
from tavern.core.prompt import estimate_tokens
from tavern.services import character_tree
from tavern.util.ids import now_iso

from . import chapters, faces, layers, pieces, recall, search, store, threads

MAX_OFFERS = 40  # chapter / piece offers per reply at most (the assembler sends only what was left out and fits)
SCAN_CHARS = 4000
STICKY_SCORE = search.MIN_SCORE  # a chapter kept only by the sticky rule ranks after everything found now

# Frozen prefix snapshots so Memory++ never mutates the start of the prompt (KV-cache) until the user
# explicitly clicks «Сбросить кэш» for the connection (or switches branches / chat members).
_PREFIX_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}


def clear_prefix_cache(connection_id: str | None = None) -> None:
    """Drop frozen Memory++ prefix snapshots (for one connection or all)."""
    if not connection_id:
        _PREFIX_CACHE.clear()
        return
    for key in [k for k in _PREFIX_CACHE if k[4] == connection_id]:
        _PREFIX_CACHE.pop(key, None)


def tail(history: list[dict[str, Any]], max_context: int, percent: float, minimum: int) -> tuple[str | None, set[str]]:
    """(id of the oldest message of the live tail, ids of the tail). Walks back from the newest message, skipping
    messages hidden from the model, until `percent` of the window and at least `minimum` messages are taken."""
    budget = max_context * percent / 100
    used = 0
    taken: list[str] = []
    for message in reversed(history):
        if message.get("exclude_from_prompt"):
            continue
        if len(taken) >= minimum and used >= budget:
            break
        taken.append(message["id"])
        used += estimate_tokens(message.get("content") or "")
    if not taken:
        return None, set()
    return taken[-1], set(taken)


def budget(settings: dict[str, Any], max_context: int) -> int:
    """The memory's own budget: `memory_percent` of the window, but never less than `memory_tokens`."""
    floor = int(settings.get("memory_tokens") or 0)
    percent = float(settings.get("memory_percent") or 0)
    return max(floor, int(max_context * percent / 100))


def scan_texts(history: list[dict[str, Any]], count: int) -> list[str]:
    """The last `count` conversation messages' text, for the keyword part of the query."""
    chosen = [m for m in history if pieces.eligible(m)]
    return [m["content"][-SCAN_CHARS:] for m in chosen[-count:]]


def wants_meaning(api: Any, value: bool = False, chat: dict[str, Any] | None = None) -> bool | None:
    """Filter `meaning.wanted`: yes when memory is on for the chat and some of its items have a current vector."""
    if not chat or not store.is_enabled(api.ctx.db, chat["id"]):
        return None
    model = api.vectors_model()
    if not model:
        return None
    return True if store.vector_count(api.ctx.db, chat["id"], model) > 0 else None


@lru_cache(maxsize=4096)
def summary_keywords(text: str) -> tuple[str, ...]:
    return tuple(pieces.keywords(text))


@dataclass
class Offer:
    """One thing the memory may send: its rank score, its story position, and the extras (alternatives)."""

    score: float
    order: int
    extras: list[Extra]
    hits: dict[str, tuple[str, str]] = field(default_factory=dict)  # extra source -> (chapter id, form) to remember


def _speaker(prompt: Any) -> tuple[str, bool]:
    """(the speaking member's character id, several characters in the chat). '' = the user's own turn."""
    if getattr(prompt, "impersonate", False):
        return "", bool(prompt.several)
    primary = next((m for m in prompt.members if m.primary), None)
    return (primary.character_id if primary else ""), bool(prompt.several)


def _allowed_placed(db: Any, chat_id: str, history: list[dict[str, Any]], prompt: Any) -> list[chapters.Placed]:
    placed = [p for p in chapters.placed(store.chapter_rows(db, chat_id), history) if p.row["state"] != "deleted"]
    speaker, several = _speaker(prompt)
    flags = store.member_flags(db, chat_id)
    remembers_all = bool(flags.get(speaker, {}).get("remembers_all"))
    return [p for p in placed
            if search.member_allowed(p.row["participants"], speaker, several=several, remembers_all=remembers_all)]


def _preset_trims_history(prompt: Any) -> bool:
    preset = getattr(prompt, "preset", None) or {}
    hist = preset.get("history") if isinstance(preset, dict) else {}
    if not isinstance(hist, dict):
        return False
    mode = hist.get("mode")
    return mode == "last" or int(hist.get("max_tokens") or 0) > 0


async def contribute(api: Any, cache: store.VectorCache, job: Any, pending: dict[str, Any] | None = None,
                     _unused_docs_cache: Any = None) -> None:
    """The `chat.before_generate` handler: index, active recall, layers, threads, faces, tail, passive offers."""
    ctx = api.ctx
    db = ctx.db
    chat_id = job.chat["id"]
    prompt = job.prompt_input
    if prompt is None or not store.is_enabled(db, chat_id):
        return
    settings = api.settings
    history = list(job.history)
    history_ids = {m["id"] for m in history}
    preserve_cache = bool(getattr(job, "preserve_cache", True))
    recall_depth = max(0, int(settings.get("recall_depth", 1)))
    dynamic_depth = recall_depth if preserve_cache else None
    speaker_id, _ = _speaker(prompt)
    meaning_messages = int(character_tree.retrieval_settings(ctx).get("meaning_messages") or 3)
    scan = scan_texts(history, meaning_messages)

    allowed_placed = _allowed_placed(db, chat_id, history, prompt)
    sums = store.current_summaries(db, chat_id)

    flags = store.member_flags(db, chat_id)
    member_sig = (
        tuple((m.character_id, bool(m.is_me), bool(m.primary)) for m in prompt.members),
        tuple(sorted(k for k, v in flags.items() if v.get("no_layer"))),
        bool(settings.get("development")),
        bool(settings.get("now_lines")),
        bool(settings.get("threads")),
        bool(settings.get("quests")),
        bool(settings.get("recall", True)),
    )
    conn_id = str(getattr(job, "connection_id", "") or "")
    cache_epoch = int(getattr(job, "cache_epoch", 0) or 0)
    prefix_key = (id(db), chat_id, speaker_id, member_sig, conn_id, cache_epoch)
    turn_k = character_tree.turn_key(history)
    snap = _PREFIX_CACHE.get(prefix_key) if preserve_cache else None
    snap_valid = (
        snap is not None
        and (not snap["anchor_tip_id"] or snap["anchor_tip_id"] in history_ids or snap["anchor_turn_key"] == turn_k)
    )

    if snap_valid:
        plot_text = snap["plot_text"]
        if plot_text:
            prompt.values["summary"] = plot_text
        layers.apply_collected(prompt, snap["dev_extras"], snap["now_lines"])
        if snap["index_extra"] is not None:
            prompt.extras.append(snap["index_extra"])
        for vow in snap["vow_extras"]:
            prompt.extras.append(vow)
        skip_pinned = True
    else:
        plot = store.plot_for_path(db, chat_id, history_ids)
        plot_text = plot["text"].strip() if (plot is not None and plot["text"].strip()) else ""
        if plot_text:
            prompt.values["summary"] = plot_text  # {{summary}} in a preset, whatever the window
        dev_extras, now_lines = layers.collect(api, job, history)
        layers.apply_collected(prompt, dev_extras, now_lines)
        index_text = recall.chapter_index(allowed_placed, sums, history)
        index_extra = Extra(
            text=index_text,
            source="plugin:memory:index",
            label="Оглавление истории",
            place="memory",
            drop_rank=recall.INDEX_DROP_RANK,
            order=-2,
        ) if (index_text and settings.get("recall", True)) else None
        if index_extra is not None:
            prompt.extras.append(index_extra)
        skip_pinned = False

    # Build lists of active faces & active threads visible to speaker so Active Recall can reference them
    members = {m["character_id"] for m in ctx.members.list(chat_id)}
    active_faces, _ = faces.eligible(ctx, chat_id, members) if faces.faces_on(settings) else ([], set())
    active_threads: list[tuple[dict[str, Any], Any]] = []
    if threads.threads_on(settings):
        speaker, _ = _speaker(prompt)
        persona = threads.persona_ids(ctx, chat_id)
        if getattr(prompt, "impersonate", False):
            speakers = persona
        else:
            others_m = [m for m in prompt.members if not m.is_me]
            primary = next((m for m in prompt.members if m.primary), others_m[0] if others_m else None)
            speakers = persona if (primary and primary.is_me) else ({primary.character_id} if primary else persona)
        remembers_all = any(flags.get(s, {}).get("remembers_all") for s in speakers)
        for row, state in threads.on_branch(db, chat_id, history_ids, quests=threads.quests_on(settings)):
            status, knows = threads.status_of(state), threads.knows_of(row, state)
            if status in ("kept", "dropped"):
                continue
            if not threads.may_know(row, knows, speakers, persona, remembers_all=remembers_all):
                continue
            active_threads.append((row, state))

    primary_m = next((m for m in prompt.members if m.primary), None)
    speaker_name = prompt.user_name if getattr(prompt, "impersonate", False) else (primary_m.name if primary_m else "")
    gen_kind = getattr(prompt, "generation_kind", "normal") or "normal"
    if gen_kind == "continue":
        recalled = {"extras": [], "chapter_ids": set(), "face_ids": set(), "thread_ids": set(),
                    "used": False, "error": "", "trace": [], "reason": "skipped:continue"}
    else:
        recalled = await recall.active_recall(
            api, job, history, allowed_placed, sums, active_faces, active_threads, scan,
            cache=cache, speaker_id=speaker_id, speaker_name=speaker_name,
        )
    for extra in recalled["extras"]:
        prompt.extras.append(extra)
    # When active_recall is off (`recall=False`), fall back to ranking chapters by vector/keywords even in legacy callers.
    vow_extras = threads.contribute(
        api, cache, job, history, scan,
        recalled_ids=recalled["thread_ids"] if recalled["used"] else None,
        depth_for_dynamic=dynamic_depth,
        skip_pinned=skip_pinned,
    )
    if preserve_cache and not snap_valid:
        if len(_PREFIX_CACHE) > 128:
            _PREFIX_CACHE.clear()
        _PREFIX_CACHE[prefix_key] = {
            "anchor_tip_id": history[-1]["id"] if history else "",
            "anchor_turn_key": turn_k,
            "plot_text": plot_text,
            "dev_extras": list(dev_extras),
            "now_lines": dict(now_lines),
            "index_extra": index_extra,
            "vow_extras": list(vow_extras),
        }
    faces.contribute(
        api, cache, job, history, scan,
        recalled_ids=recalled["face_ids"] if recalled["used"] else None,
        depth_for_dynamic=dynamic_depth,
    )

    remember: dict[str, tuple[str, str]] = {}
    generation = 0
    trims_by_preset = _preset_trims_history(prompt)
    if job.max_context_tokens or trims_by_preset:
        eff_window = int(job.max_context_tokens or 16000)
        tail_from, tail_ids = tail(history, eff_window, float(settings["tail_percent"]), int(settings["tail_min"]))
        if tail_from is not None:
            if job.max_context_tokens:
                prompt.tail_from = tail_from
                prompt.memory_reserve = budget(settings, job.max_context_tokens)
            elif not prompt.memory_reserve:
                prompt.memory_reserve = int(settings.get("memory_tokens") or 1500)
            tip = character_tree.turn_key(history)
            generation = store.next_generation(db, chat_id, tip=tip)
            first: list[Offer] = []
            if plot_text:
                first.append(Offer(2.0, -1, [Extra(
                    text=f"[Сюжет до сих пор]\n{plot_text}",
                    source="plugin:memory:plot", label="Сюжет до сих пор", if_dropped=True)]))
            offers = _chapter_offers(api, cache, job, history, tail_ids, generation,
                                     skip_chapters=recalled["chapter_ids"], dynamic_depth=dynamic_depth)
            offers.sort(key=lambda o: (-round(o.score, 6), o.order))
            for offer in [*first, *offers[:MAX_OFFERS]]:
                for extra in offer.extras:
                    extra.order = offer.order
                    prompt.extras.append(extra)
                remember.update(offer.hits)

    if pending is not None:
        if len(pending) > 50:  # replies that never reached prompt.built (a failure before it)
            pending.clear()
        pending[job.message_id or chat_id] = {
            "chat_id": chat_id,
            "generation": generation,
            "hits": remember,
            "recall_used": recalled["used"],
            "recall_error": recalled["error"],
            "recall_trace": recalled.get("trace") or [],
            "recall_reason": recalled.get("reason") or "",
            "history_total": sum(1 for m in history if not m.get("exclude_from_prompt")),
            "max_context_tokens": int(job.max_context_tokens or 0),
        }


def record_hits(api: Any, job: Any, pending: dict[str, Any]) -> None:
    """`prompt.built`: remember sticky chapters and save diagnostic snapshot of what went into the prompt."""
    found = pending.pop(job.message_id or job.chat["id"], None)
    if not found or job.prompt is None:
        return
    chat_id = found["chat_id"]
    sent = {entry.source for entry in job.prompt.entries}
    items = [(chapter_id, found["generation"], what) for source, (chapter_id, what) in found["hits"].items()
             if source in sent and found["generation"]]
    if items:
        store.put_hits(api.ctx.db, chat_id, items)

    history_sent = sum(1 for e in job.prompt.entries if str(e.source or "").startswith("message:"))
    history_total = int(found.get("history_total") or history_sent)
    history_dropped = max(0, history_total - history_sent)
    lore_entries = [e for e in job.prompt.entries if "lore" in str(e.source or "") or str(e.kind or "") == "lore"]
    memory_entries = [
        {"label": e.label or e.source, "source": e.source, "tokens": estimate_tokens(e.text)}
        for e in job.prompt.entries
        if str(e.source or "").startswith("plugin:memory:")
    ]
    dropped_info = getattr(job.prompt, "dropped", None) or {}
    extras_dropped = list(dropped_info.get("extras") or [])
    store.save_last_inject(api.ctx.db, chat_id, {
        "at": now_iso(),
        "max_context_tokens": int(found.get("max_context_tokens") or 0),
        "history_total": history_total,
        "history_sent": history_sent,
        "history_dropped": history_dropped,
        "lore_count": len(lore_entries),
        "lore_tokens": sum(estimate_tokens(e.text) for e in lore_entries),
        "memory_entries": memory_entries,
        "recall_used": bool(found.get("recall_used")),
        "recall_error": str(found.get("recall_error") or ""),
        "recall_trace": list(found.get("recall_trace") or []),
        "recall_reason": str(found.get("recall_reason") or ""),
        "extras_dropped": extras_dropped,
    })


def _chapter_offers(api: Any, cache: store.VectorCache, job: Any, history: list[dict[str, Any]],
                    tail_ids: set[str], generation: int, *,
                    skip_chapters: set[str] | None = None,
                    dynamic_depth: int | None = None) -> list[Offer]:
    ctx = api.ctx
    db = ctx.db
    chat_id = job.chat["id"]
    prompt = job.prompt_input
    settings = api.settings
    index = {m["id"]: i for i, m in enumerate(history)}
    tail_start = min((index[i] for i in tail_ids if i in index), default=len(history))
    all_placed = [p for p in chapters.placed(store.chapter_rows(db, chat_id), history) if p.row["state"] != "deleted"]
    numbers = {p.row["id"]: n for n, p in enumerate(all_placed, 1)}
    speaker, several = _speaker(prompt)
    flags = store.member_flags(db, chat_id)
    remembers_all = bool(flags.get(speaker, {}).get("remembers_all"))
    allowed = {p.row["id"] for p in all_placed
               if search.member_allowed(p.row["participants"], speaker, several=several, remembers_all=remembers_all)}
    placed = [p for p in all_placed if p.row["id"] in allowed]
    home_of: dict[int, chapters.Placed] = {}
    for p in placed:
        for i in range(p.lo, p.hi + 1):
            home_of[i] = p
    closed_by_others = {i for p in all_placed if p.row["id"] not in allowed for i in range(p.lo, p.hi + 1)}
    skipped = skip_chapters or set()
    candidates = [search.Candidate(p["id"], p["message_id"], index[p["message_id"]], p["hash"], p["tokens"],
                                   tuple(p["keywords"]))
                  for p in store.pieces(db, chat_id)
                  if p["message_id"] in index and p["message_id"] not in tail_ids
                  and index[p["message_id"]] not in closed_by_others
                  and not (home_of.get(index[p["message_id"]]) and home_of[index[p["message_id"]]].row["id"] in skipped)]
    summaries = store.current_summaries(db, chat_id)
    summary_of: dict[str, dict[str, Any]] = {}
    for p in placed:
        if p.row["id"] in skipped:
            continue
        summary = summaries.get(p.row["id"])
        if summary is None or not summary["text"].strip() or p.hi >= tail_start:
            continue  # a chapter reaching into the live tail can never be left out whole
        summary_of[p.row["id"]] = summary
        text = summary["text"]
        candidates.append(search.Candidate("s:" + p.row["id"], p.row["last_id"], p.lo, pieces.text_hash(text),
                                           estimate_tokens(text), summary_keywords(text)))
    hits = {cid: hit for cid, hit in store.hits(db, chat_id).items()
            if cid not in skipped and search.sticky_live(hit[0], generation, int(settings.get("sticky") or 0))}
    if not candidates:
        return []
    model = api.vectors_model()
    vectors = cache.get(db, chat_id, model) if model else {}
    meaning = getattr(job, "meaning", None)
    queries: list[array] = []
    if meaning is not None and meaning.queries and not meaning.error and meaning.model == model:
        queries = [search.unit(q) for q in meaning.queries]
    retrieval = character_tree.retrieval_settings(ctx)
    texts = scan_texts(history, int(retrieval.get("meaning_messages") or 3))
    # Do NOT pass [m.name for m in prompt.members]: inflating matches on speaker names pulled random chapters
    stems = search.query_stems(texts)
    scored = search.score(candidates, vectors, queries, stems, float(retrieval["threshold"]))
    piece_rows = [c for c in candidates if not c.piece_id.startswith("s:")]

    summary_score: dict[str, float] = {}
    by_chapter: dict[str, list[search.Scored]] = {}
    loose: list[search.Scored] = []
    for item in scored:
        if item.candidate.piece_id.startswith("s:"):
            summary_score[item.candidate.piece_id[2:]] = item.score
            continue
        home = home_of.get(item.candidate.index)
        if home is not None:
            by_chapter.setdefault(home.row["id"], []).append(item)
        else:
            loose.append(item)

    def head(p: chapters.Placed) -> str:
        title = p.row["title"]
        return f"Глава {numbers[p.row['id']]}" + (f". {title}" if title else "")

    dyn_place = "depth" if dynamic_depth is not None else "memory"
    dyn_depth = dynamic_depth if dynamic_depth is not None else 0

    def pieces_extra(p: chapters.Placed, group: list[search.Candidate]) -> Extra | None:
        parts = [(c, _text(history, c)) for c in group]
        parts = [(c, t) for c, t in parts if t is not None]
        if not parts:
            return None
        body = "\n".join(f"{_label(history, c.index)}: {t}" for c, t in parts)
        first, last = history[parts[0][0].index]["id"], history[parts[-1][0].index]["id"]
        return Extra(text=f"[Ранее в истории: {head(p)}]\n{body}", source=f"plugin:memory:chapter:{p.row['id']}",
                     label=f"Ранее в истории: {head(p)} (отрывки)", place=dyn_place, depth=dyn_depth,
                     covers=(first, last), group=p.row["id"])

    def neighbours(p: chapters.Placed, best_id: str) -> list[search.Candidate]:
        near = sorted((c for c in piece_rows if p.lo <= c.index <= p.hi), key=lambda c: (c.index, c.piece_id))
        at = next((i for i, c in enumerate(near) if c.piece_id == best_id), None)
        return [] if at is None else near[max(0, at - 1):at + 2]

    def summary_extra(p: chapters.Placed) -> Extra:
        text = summary_of[p.row["id"]]["text"].strip()
        return Extra(text=f"[Ранее в истории: {head(p)}]\n{text}", source=f"plugin:memory:summary:{p.row['id']}",
                     label=f"Ранее в истории: {head(p)} (пересказ)", place=dyn_place, depth=dyn_depth,
                     covers=(history[p.lo]["id"], history[p.hi]["id"]), group=p.row["id"])

    def whole_extra(p: chapters.Placed) -> Extra:
        lines = [f"{m.get('name') or m['role']}: {m['content']}" for m in history[p.lo:p.hi + 1] if pieces.eligible(m)]
        return Extra(text=f"[Ранее в истории: {head(p)}]\n" + "\n".join(lines),
                     source=f"plugin:memory:whole:{p.row['id']}", label=f"Ранее в истории: {head(p)} (вся)",
                     place=dyn_place, depth=dyn_depth,
                     covers=(history[p.lo]["id"], history[p.hi]["id"]), group=p.row["id"])

    def offer(p: chapters.Placed, form: str, score: float, group: list[search.Candidate]) -> Offer | None:
        extras: list[Extra] = []
        hits_map: dict[str, tuple[str, str]] = {}
        if form == "whole":
            extra = whole_extra(p)
            extras.append(extra)
            hits_map[extra.source] = (p.row["id"], "whole")
        elif form == "summary" and p.row["id"] in summary_of:
            extra = summary_extra(p)
            extras.append(extra)
            hits_map[extra.source] = (p.row["id"], "summary")
        piece_extra = pieces_extra(p, group) if group else None
        if piece_extra is not None:
            extras.append(piece_extra)
            hits_map[piece_extra.source] = (p.row["id"], "pieces:" + ",".join(c.piece_id for c in group))
        return Offer(score, p.lo, extras, hits_map) if extras else None

    out: list[Offer] = []
    for p in placed:
        cid = p.row["id"]
        if cid in skipped:
            continue
        found = by_chapter.get(cid, [])
        s_score = summary_score.get(cid)
        best = found[0] if found else None
        p_score = best.score if best else 0.0
        if best is None and s_score is None:
            hit = hits.get(cid)
            if hit is None:
                continue
            what = hit[1]
            if what.startswith("pieces:"):
                wanted = set(what[len("pieces:"):].split(","))
                group = [c for c in piece_rows if c.piece_id in wanted and p.lo <= c.index <= p.hi]
                made = offer(p, "pieces", STICKY_SCORE, sorted(group, key=lambda c: (c.index, c.piece_id)))
            else:
                made = offer(p, "whole" if what == "whole" and p.row["whole"] else "summary", STICKY_SCORE, [])
            if made is not None:
                made.hits = {}  # kept by the sticky rule only: not a new hit, so the window ends on time
                out.append(made)
            continue
        group = neighbours(p, best.candidate.piece_id) if best else []
        form = "whole" if p.row["whole"] else search.choose_form(s_score if cid in summary_of else None, p_score)
        made = offer(p, form, max(p_score, s_score or 0.0), group)
        if made is not None:
            out.append(made)
    for item in loose:
        candidate = item.candidate
        text = _text(history, candidate)
        if text is None:
            continue
        who = _label(history, candidate.index)
        out.append(Offer(item.score, candidate.index, [Extra(
            text=f"[Ранее в истории (отрывок), {who}]\n{text}", source=f"plugin:memory:piece:{candidate.piece_id}",
            label=f"Ранее в истории (отрывок): {who}", place=dyn_place, depth=dyn_depth,
            covers=(history[candidate.index]["id"], history[candidate.index]["id"]))]))
    return out


def _label(history: list[dict[str, Any]], index: int) -> str:
    message = history[index]
    return f"№{message['depth'] + 1} {message.get('name') or message['role']}"


def _text(history: list[dict[str, Any]], candidate: search.Candidate) -> str | None:
    message = history[candidate.index]
    spec = {s.hash: s for s in pieces.specs_for(message)}.get(candidate.hash)
    return None if spec is None else spec.text
