"""«Слово и нити» v2: free-form event categories, pinning, and full status lifecycle per branch.

Key v2 changes:
  * No hardcoded kind enum: `kind` is any concise free-form label written by the model or user (1..40 chars),
    while old keys (promise/vow/claim/debt/secret/quest) still render nicely via `LEGACY_KIND_RU`.
  * Separate `pinned` flag («всегда в промпте», replacing the hardcoded `kind == 'vow'` check).
  * Separate `lock_status` flag: editing a record's quote or adding a record manually NO LONGER freezes its
    status lifecycle; `apply()` keeps checking open records and sets `kept` / `broken` / `dropped` unless
    `lock_status` is explicitly enabled.
  * Closed records (`kept` and `dropped`) are excluded from prompt injection; `broken` only goes if explicitly
    matched as past context.
  * `check_open()` action lets the user trigger an immediate status review of all open records against recent
    messages/chapters right from the «Слово и нити» tab.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from tavern.core.assembly import Extra
from tavern.core.llm import StructuredOutputError, is_context_overflow
from tavern.core.prompt import estimate_tokens
from tavern.errors import AppError, NotFound
from tavern.plugins.manager import PluginRefused
from tavern.providers.base import ProviderError
from tavern.services import cast, character_tree, embeddings
from tavern.util.ids import now_iso

from . import chapters, layers, pieces, prompts, search, store, summaries

KINDS = prompts.THREAD_KINDS
STATUSES = ("active", "kept", "broken", "dropped")
KIND_RU = {"promise": "обещание", "vow": "клятва / принцип", "claim": "сказано о себе / мире",
           "debt": "долг / уговор", "secret": "тайна", "quest": "задание"}
KIND_SUGGESTIONS = ("обещание", "клятва", "сделка", "долг", "тайна", "задание", "угроза", "уговор", "пророчество")
STATUS_RU = {"active": "в силе", "kept": "выполнено", "broken": "нарушено", "dropped": "снято"}
STATUS_WORDS = {"fulfilled": "kept", "done": "kept", "complete": "kept", "completed": "kept", "kept": "kept",
                "broken": "broken", "violated": "broken", "dropped": "dropped", "released": "dropped",
                "cancelled": "dropped", "canceled": "dropped", "moot": "dropped", "active": "active", "open": "active"}
SECRET_KINDS = frozenset({"secret", "тайна", "секрет"})
MAX_TRIES = 3
MAX_OPEN = 40
MAX_RELEVANT = 8
MAX_PINNED = 10
MAX_QUOTE = 400
MIN_QUOTE = 3
MAX_KIND = 40
THREADS_DROP_RANK = 45
PINNED_DROP_RANK = 58
IMPORTANCE_WEIGHT = 0.05


class ThreadError(AppError):
    code = "memory_thread"
    status = 409


def threads_on(settings: dict[str, Any]) -> bool:
    return bool(settings.get("threads"))


def quests_on(settings: dict[str, Any]) -> bool:
    return bool(settings.get("quests"))


def kind_label(kind: str) -> str:
    return KIND_RU.get(kind, kind)


def is_secret(kind: str) -> bool:
    low = kind.strip().casefold()
    return low in SECRET_KINDS or low.startswith(("secret ", "тайна ", "секрет "))


def is_quest(kind: str) -> bool:
    low = kind.strip().casefold()
    return low in ("quest", "задание", "квест") or low.startswith(("quest ", "задание ", "квест "))


def clean_kind(raw: Any) -> str:
    text = " ".join(str(raw or "").split()).strip(" .,:;\"'«»")[:MAX_KIND]
    return text


def persona_ids(ctx: Any, chat_id: str) -> set[str]:
    return {"user", layers.persona_target(ctx, chat_id)}


_QUOTES = re.compile(r"[«»\"“”„'‘’]")


def norm(text: str) -> str:
    return " ".join(_QUOTES.sub("", text).casefold().replace("ё", "е").split())


def on_branch(db: Any, chat_id: str, path_ids: set[str], *, quests: bool = True,
              deleted: bool = False) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    """(record, its status row on the branch or None = в силе) for the records of the branch, oldest first."""
    states = store.states_for_path(db, chat_id, path_ids)
    out = []
    for row in store.thread_rows(db, chat_id):
        if row["anchor_id"] not in path_ids or (row["deleted"] and not deleted):
            continue
        if is_quest(row["kind"]) and not quests:
            continue
        found = states.get(row["id"])
        out.append((row, found[0] if found else None))
    return out


def status_of(state: dict[str, Any] | None) -> str:
    return state["status"] if state else "active"


def knows_of(row: dict[str, Any], state: dict[str, Any] | None) -> list[str]:
    return list(state["knows"]) if state else list(row["knows"])


def may_know(row: dict[str, Any], knows: list[str], speakers: set[str], persona: set[str], *,
             remembers_all: bool = False) -> bool:
    if remembers_all or row["who"] in speakers:
        return True
    if is_secret(row["kind"]):
        return bool(speakers & set(knows))
    return row["to_whom"] in speakers or (row["who"] in persona and row["to_whom"] == "")


def names(ctx: Any, chat_id: str) -> dict[str, str]:
    from . import faces

    out = {m["character_id"]: m["name"] for m in ctx.members.list(chat_id)}
    out.update({p["target"]: p["name"] for p in faces.people(ctx, chat_id)})
    user = cast.user_name(ctx, chat_id)
    for target in persona_ids(ctx, chat_id):
        out[target] = user
    return out


def name_of(ctx: Any, known: dict[str, str], target: str) -> str:
    if not target:
        return ""
    if target not in known and target.startswith(store.FACE_PREFIX):
        face = store.get_face(ctx.db, target[len(store.FACE_PREFIX):])
        known[target] = face["name"] if face else "?"
    if target not in known:
        try:
            known[target] = ctx.characters.get(target)["name"]
        except NotFound:
            known[target] = "?"
    return known[target]


# -- the prompt (inside the reply, no request) -----------------------------------------------------


def line(row: dict[str, Any], status: str, knows: list[str], note: str, who: str, to: str, number: int | None) -> str:
    head = f"{kind_label(row['kind'])} · {who}" + (f" → {to}" if to else "")
    tail = STATUS_RU.get(status, status) + (f" ({note})" if note and status != "active" else "")
    where = f", №{number}" if number else ""
    known = f" Знают: {', '.join(knows)}." if is_secret(row["kind"]) and knows else ""
    return f"- {head} ({tail}{where}): «{row['quote']}»{known}"


def contribute(api: Any, cache: store.VectorCache, job: Any, history: list[dict[str, Any]], scan: list[str],
               *, recalled_ids: set[str] | None = None, depth_for_dynamic: int | None = None,
               skip_pinned: bool = False) -> list[Extra]:
    """The speaker's pinned records after their card and active relevant records (at `depth` when cache-safe,
    else in the memory spot). Returns any pinned extras built on this call."""
    settings = api.settings
    if not threads_on(settings):
        return []
    ctx = api.ctx
    db = ctx.db
    chat_id = job.chat["id"]
    prompt = job.prompt_input
    index = {m["id"]: i for i, m in enumerate(history)}
    items = on_branch(db, chat_id, set(index), quests=quests_on(settings))
    if not items:
        return []
    persona = persona_ids(ctx, chat_id)
    me = next((m for m in prompt.members if m.is_me), None)
    if prompt.impersonate:
        speakers, owner, name = persona, (me.character_id if me else ""), prompt.user_name
    else:
        others_m = [m for m in prompt.members if not m.is_me]
        primary = next((m for m in prompt.members if m.primary), others_m[0] if others_m else None)
        if primary is None:
            return []
        speakers = persona if primary.is_me else {primary.character_id}
        owner, name = primary.character_id, primary.name
    flags = store.member_flags(db, chat_id)
    remembers_all = any(flags.get(s, {}).get("remembers_all") for s in speakers)
    pinned: list[tuple[dict[str, Any], str, list[str], str]] = []
    others: list[tuple[dict[str, Any], str, list[str], str]] = []
    for row, state in items:
        status, knows = status_of(state), knows_of(row, state)
        # Closed records (fulfilled/dropped) stay out of the prompt completely.
        if status in ("kept", "dropped") or not may_know(row, knows, speakers, persona, remembers_all=remembers_all):
            continue
        item = (row, status, knows, state["note"] if state else "")
        if row["pinned"] and row["who"] in speakers and status == "active":
            pinned.append(item)
        elif status == "active" or (recalled_ids and row["id"] in recalled_ids):
            others.append(item)
    known = names(ctx, chat_id)
    number = {m["id"]: int(m["depth"]) + 1 for m in history}
    pinned_extras: list[Extra] = []
    if pinned and not skip_pinned:
        pinned.sort(key=lambda v: (-v[0]["importance"], index[v[0]["anchor_id"]]))
        body = "\n".join(f"- [{kind_label(row['kind'])}] «{row['quote']}» (№{number[row['message_id']]})"
                         if row["message_id"] in number else f"- [{kind_label(row['kind'])}] «{row['quote']}»"
                         for row, *_ in pinned[:MAX_PINNED])
        vow_extra = Extra(
            text=f"[Клятвы и принципы {name} — в силе, пока не нарушены; {name} держится их]\n{body}",
            source=f"plugin:memory:vows:{owner or 'user'}", label=f"Закреплено: {name}",
            place="after_card" if owner else "memory", owner=owner, drop_rank=PINNED_DROP_RANK)
        pinned_extras.append(vow_extra)
        prompt.extras.append(vow_extra)
    chosen: list[tuple[dict[str, Any], str, list[str], str]] = []
    if recalled_ids is not None:
        chosen = [item for item in others if item[0]["id"] in recalled_ids]
    if not chosen:
        chosen = relevant(api, cache, job, history, index, others, scan)
    if chosen:
        chosen.sort(key=lambda v: index[v[0]["anchor_id"]])
        body = "\n".join(line(row, status, [name_of(ctx, known, k) for k in knows], note,
                              name_of(ctx, known, row["who"]), name_of(ctx, known, row["to_whom"]),
                              number.get(row["message_id"] or ""))
                         for row, status, knows, note in chosen)
        prompt.extras.append(Extra(
            text=f"[Слово и нити — что было обещано, сказано и доверено; что из этого знает {name}, статус на сейчас]\n"
                 f"{body}",
            source=f"plugin:memory:threads:{owner or 'user'}", label=f"Слово и нити: {name}",
            place="depth" if depth_for_dynamic is not None else "memory",
            depth=depth_for_dynamic if depth_for_dynamic is not None else 0,
            drop_rank=THREADS_DROP_RANK))
    return pinned_extras


def relevant(api: Any, cache: store.VectorCache, job: Any, history: list[dict[str, Any]], index: dict[str, int],
             items: list[tuple[dict[str, Any], str, list[str], str]], scan: list[str],
             ) -> list[tuple[dict[str, Any], str, list[str], str]]:
    if not items:
        return []
    ctx = api.ctx
    db = ctx.db
    chat_id = job.chat["id"]
    candidates = [search.Candidate("t:" + row["id"], row["anchor_id"], index[row["anchor_id"]],
                                   pieces.text_hash(row["quote"]), estimate_tokens(row["quote"]), tuple(row["keywords"]))
                  for row, *_ in items]
    corpus = [search.Candidate(p["id"], p["message_id"], 0, p["hash"], 0, tuple(p["keywords"]))
              for p in store.pieces(db, chat_id)]
    model = api.vectors_model()
    vectors = cache.get(db, chat_id, model) if model else {}
    meaning = getattr(job, "meaning", None)
    queries = []
    if meaning is not None and meaning.queries and not meaning.error and meaning.model == model:
        queries = [search.unit(q) for q in meaning.queries]
    threshold = float(character_tree.retrieval_settings(ctx)["threshold"])
    scored = search.score(candidates, vectors, queries, search.query_stems(scan), threshold,
                          idf=search.idf_table(candidates + corpus))
    by_id = {"t:" + row["id"]: (row, status, knows, note) for row, status, knows, note in items}
    ranked = sorted(scored, key=lambda s: -(s.score + IMPORTANCE_WEIGHT * by_id[s.candidate.piece_id][0]["importance"]))
    return [by_id[s.candidate.piece_id] for s in ranked[:MAX_RELEVANT]]


def vector_items(api: Any, chat_id: str, path: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    if not threads_on(api.settings):
        return []
    ids = {m["id"] for m in path}
    return [("t:" + r["id"], r["quote"], pieces.text_hash(r["quote"])) for r in store.thread_rows(api.ctx.db, chat_id)
            if not r["deleted"] and r["anchor_id"] in ids]


# -- the job step ----------------------------------------------------------------------------------


def people_of(ctx: Any, chat_id: str, p: chapters.Placed | None, path: list[dict[str, Any]] | None = None,
              messages: list[dict[str, Any]] | None = None) -> list[dict[str, str]]:
    """The people of a chapter's (or tail's) request with codes."""
    from . import faces

    persona = layers.persona_target(ctx, chat_id)
    targets = [(t["target"], t["name"]) for t in layers.targets(ctx, chat_id)]
    known = names(ctx, chat_id)
    if p is not None:
        for target in p.row["participants"]:
            target = persona if target == "user" else target
            if all(target != t for t, _ in targets):
                targets.append((target, name_of(ctx, known, target)))
    path = path if path is not None else ctx.chats.active_path(chat_id)
    msgs = messages if messages is not None else (chapters.eligible_in(path, p.lo, p.hi) if p is not None else [])
    text = "\n".join(m.get("content") or "" for m in msgs)
    for face in faces.named_in(ctx, chat_id, text):
        if all(faces.target(face["id"]) != t for t, _ in targets):
            targets.append((faces.target(face["id"]), face["name"]))
    return [{"code": f"C{i}", "target": t, "name": n} for i, (t, n) in enumerate(targets, 1)]


def _build_request(api: Any, chat_id: str, path: list[dict[str, Any]], p: chapters.Placed | None,
                   messages: list[dict[str, Any]], people: list[dict[str, str]], *,
                   max_tokens: int = prompts.MAX_INPUT_TOKENS, open_only_active: bool = False) -> dict[str, Any]:
    ctx = api.ctx
    index = chapters.index_of(path)
    by_target = {x["target"]: x["name"] for x in people}
    known = names(ctx, chat_id)
    open_rows = []
    for row, state in on_branch(ctx.db, chat_id, {m["id"] for m in path}, quests=quests_on(api.settings)):
        status = status_of(state)
        if p is not None and index[row["anchor_id"]] > p.hi:
            continue
        if open_only_active:
            if row["lock_status"] or status != "active":
                continue
        elif status == "dropped" or (status != "active" and not is_secret(row["kind"])):
            continue
        open_rows.append((row, status))
    if not open_only_active:
        open_rows.sort(key=lambda x: (-x[0]["importance"], -index[x[0]["anchor_id"]]))
    open_threads = [{"code": f"T{i}", "id": row["id"], "kind": row["kind"], "status": status, "quote": row["quote"],
                     "who": by_target.get(row["who"]) or name_of(ctx, known, row["who"]),
                     "to": by_target.get(row["to_whom"]) or name_of(ctx, known, row["to_whom"])}
                    for i, (row, status) in enumerate(open_rows[:MAX_OPEN], 1)]
    return {"messages": messages,
            "lines": prompts.thread_lines(messages, cast.user_name(ctx, chat_id), max_tokens=max_tokens),
            "people": people, "open": open_threads, "quests": quests_on(api.settings)}


def plan(api: Any, chat_id: str, path: list[dict[str, Any]], p: chapters.Placed,
         *, max_tokens: int = prompts.MAX_INPUT_TOKENS) -> dict[str, Any]:
    messages = chapters.eligible_in(path, p.lo, p.hi)
    people = people_of(api.ctx, chat_id, p, path, messages)
    return _build_request(api, chat_id, path, p, messages, people, max_tokens=max_tokens)


async def ask(llm: Any, request: dict[str, Any], *, budget: int = prompts.MAX_INPUT_TOKENS,
              on_shrink: Any = None, allow_shrink: bool = True) -> dict[str, Any]:
    current = max(prompts.EMERGENCY_MIN_TOKENS, int(budget or prompts.MAX_INPUT_TOKENS))
    for attempt in range(6):
        messages = prompts.thread_messages(request["lines"], request["people"], request["open"],
                                           quests=request["quests"], max_tokens=current)
        try:
            return await llm.generate_json(messages, schema=prompts.THREAD_SCHEMA)
        except ProviderError as exc:
            if not allow_shrink or not is_context_overflow(exc) or attempt == 5 or current <= prompts.EMERGENCY_MIN_TOKENS:
                raise
            current = max(prompts.EMERGENCY_MIN_TOKENS, current // 2)
            if on_shrink is not None:
                on_shrink(current)
    raise AssertionError("unreachable")


def _resolver(people: list[dict[str, str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for person in people:
        out.setdefault(person["code"].casefold(), person["target"])
        out.setdefault(person["name"].casefold(), person["target"])
    return out


def _number(value: Any) -> int | None:
    try:
        return int(str(value).strip().lstrip("№#").strip())
    except (TypeError, ValueError):
        return None


def find_message(quote: str, preferred: dict[str, Any] | None, messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    wanted = norm(quote)
    if not wanted:
        return None
    for message in ([preferred] if preferred else []) + messages:
        if wanted in norm(message.get("content") or ""):
            return message
    return None


def apply(db: Any, chat_id: str, p: chapters.Placed | None, request: dict[str, Any], value: dict[str, Any], *,
          existing: list[tuple[dict[str, Any], dict[str, Any] | None]]) -> dict[str, int]:
    """Keep new free-form records (exact quotes only) and status changes (unless `lock_status` is set)."""
    who_of = _resolver(request["people"])
    messages = request["messages"]
    by_number = {chapters.number_of(m): m for m in messages}
    seen = {norm(row["quote"]) for row, _ in existing}
    quests_allowed = request["quests"]
    made = changed = 0
    for item in value.get("new") or []:
        if not isinstance(item, dict):
            continue
        kind = clean_kind(item.get("kind"))
        if not kind or (is_quest(kind) and not quests_allowed):
            continue
        who = who_of.get(str(item.get("who") or "").strip().casefold())
        quote = _QUOTES.sub("", str(item.get("quote") or "")).strip()[:MAX_QUOTE]
        if not who or len(quote) < MIN_QUOTE or norm(quote) in seen:
            continue
        message = find_message(quote, by_number.get(_number(item.get("message_no")) or -1), messages)
        if message is None:
            continue
        to = who_of.get(str(item.get("to") or "").strip().casefold(), "")
        to = "" if to == who else to
        knows: list[str] = []
        if is_secret(kind):
            for target in [who, to, *[who_of.get(str(k).strip().casefold(), "") for k in item.get("knows") or []]]:
                if target and target not in knows:
                    knows.append(target)
        importance = min(3, max(1, _number(item.get("importance")) or 2))
        pinned = bool(item.get("pinned")) or kind.casefold() in ("vow", "клятва", "принцип", "клятва / принцип")
        store.put_thread(db, store.new_thread(
            chat_id, kind, who, quote, message["id"], to_whom=to, knows=knows,
            message_id=message["id"], chapter_id=p.row["id"] if p is not None else "",
            importance=importance, keywords=pieces.keywords(quote), pinned=pinned,
        ))
        seen.add(norm(quote))
        made += 1
    rows = {row["id"]: (row, state) for row, state in existing}
    codes = {t["code"].casefold(): t["id"] for t in request["open"]}
    for item in value.get("changes") or []:
        if not isinstance(item, dict):
            continue
        found = rows.get(codes.get(str(item.get("id") or "").strip().casefold(), ""))
        if found is None or found[0]["lock_status"]:
            continue
        row, state = found
        status = STATUS_WORDS.get(str(item.get("status") or "").strip().casefold())
        told = [who_of.get(str(k).strip().casefold(), "") for k in item.get("told") or []]
        knows = knows_of(row, state)
        if is_secret(row["kind"]):
            knows += [t for t in told if t and t not in knows]
        status = status or status_of(state)
        if status == status_of(state) and knows == knows_of(row, state):
            continue
        message = by_number.get(_number(item.get("message_no")) or -1) or messages[-1]
        store.put_state(db, chat_id, row["id"], message["id"], status, knows, by="auto",
                        note=str(item.get("note") or "").strip(), message_id=message["id"])
        changed += 1
    return {"new": made, "changed": changed}


async def _call_ask(client: Any, req: dict[str, Any], job: Any, budget: int, on_shrink: Any,
                    *, allow_shrink: bool = True) -> dict[str, Any]:
    async def run_one() -> dict[str, Any]:
        try:
            return await ask(client, req, budget=budget, on_shrink=on_shrink, allow_shrink=allow_shrink)
        except TypeError:  # tests monkeypatching `threads.ask` with older signature
            try:
                return await ask(client, req, budget=budget, on_shrink=on_shrink)
            except TypeError:
                try:
                    return await ask(client, req, budget=budget)
                except TypeError:
                    return await ask(client, req)

    return await (job.step(run_one) if job is not None else run_one())


async def _run_chunks(api: Any, chat_id: str, path: list[dict[str, Any]], p: chapters.Placed | None,
                      messages: list[dict[str, Any]], people: list[dict[str, str]], client: Any, job: Any,
                      budget: int, on_shrink: Any = None, *, open_only_active: bool = False,
                      chap_no: int = 0) -> dict[str, int]:
    """Process `messages` sequentially in budget-safe chunks, recursively halving any chunk that hits 400 overflow."""
    from . import diaglog

    db = api.ctx.db
    path_ids = {m["id"] for m in path}
    active_budget = max(prompts.EMERGENCY_MIN_TOKENS, int(budget or prompts.MAX_INPUT_TOKENS))

    def _note(new_b: int) -> None:
        nonlocal active_budget
        active_budget = min(active_budget, new_b)
        if on_shrink is not None:
            on_shrink(new_b)

    chunk_budget = min(1500, max(350, int(active_budget * 0.25)))
    queue = summaries._split_chunks(messages, chunk_budget)
    totals = {"new": 0, "changed": 0}
    done_chunks = 0
    while queue:
        chunk = queue.pop(0)
        total_est = done_chunks + 1 + len(queue)
        if p is not None:
            diaglog.set_activity(
                api, chat_id, stage="threads", chapter_id=p.row["id"], chapter_no=chap_no or None,
                chapter_title=p.row.get("title") or "",
                detail=f"Глава {chap_no}: нити чанк {done_chunks + 1}/{total_est} (бюджет {active_budget} т.)",
                budget=active_budget,
            )
        req = _build_request(api, chat_id, path, p, chunk, people,
                             max_tokens=active_budget, open_only_active=open_only_active)
        try:
            value = await _call_ask(client, req, job, active_budget, _note, allow_shrink=(len(chunk) == 1))
        except ProviderError as exc:
            if is_context_overflow(exc) and len(chunk) > 1:
                mid = len(chunk) // 2
                active_budget = max(prompts.EMERGENCY_MIN_TOKENS, active_budget // 2)
                _note(active_budget)
                diaglog.warn(api, "threads", "chunk_split",
                             f"400 переполнение, делю чанк ({len(chunk)} -> {mid}+{len(chunk) - mid}), бюджет {active_budget} т.",
                             chat_id=chat_id, chapter_id=p.row["id"] if p else "", budget=active_budget)
                queue = [chunk[:mid], chunk[mid:], *queue]
                continue
            raise
        existing = on_branch(db, chat_id, path_ids, deleted=True)
        res = apply(db, chat_id, p, req, value, existing=existing)
        totals["new"] += res["new"]
        totals["changed"] += res["changed"]
        done_chunks += 1
    return totals


async def check_open(api: Any, chat_id: str, path: list[dict[str, Any]], clients: Any) -> dict[str, Any]:
    """Explicit user-triggered status review of open records against the latest messages (including open tail)."""
    db = api.ctx.db
    existing = on_branch(db, chat_id, {m["id"] for m in path}, quests=quests_on(api.settings), deleted=True)
    open_items = [(row, state) for row, state in existing
                  if not row["deleted"] and not row["lock_status"] and status_of(state) == "active"]
    if not open_items:
        return {"new": 0, "changed": 0}
    messages = [m for m in path[-40:] if pieces.eligible(m)]
    if not messages:
        return {"new": 0, "changed": 0}
    people = people_of(api.ctx, chat_id, None, path, messages)
    budget = clients.input_budget("threads")
    client = clients.get("threads")
    on_shrink = (lambda b: clients.note_budget("threads", b)) if hasattr(clients, "note_budget") else None
    res = await _run_chunks(api, chat_id, path, None, messages, people, client, None, budget,
                            on_shrink=on_shrink, open_only_active=True)
    api.notify("threads", chat_id=chat_id)
    return res


def refresh(api: Any, chat_id: str, payload: dict[str, Any]) -> int:
    only_failed = not bool(payload.get("all"))
    return store.reset_runs(api.ctx.db, store.THREAD_RUNS, chat_id, only_failed=only_failed)


async def step(api: Any, chat_id: str, path: list[dict[str, Any]], job: Any, clients: Any,
               ) -> tuple[str, float | None, str]:
    """Step 7 of the job: read the next closed chapter for new threads & status updates (chunked & overflow-safe)."""
    settings = api.settings
    if not threads_on(settings):
        return "idle", None, ""
    db = api.ctx.db
    rows = chapters.placed(store.chapter_rows(db, chat_id), path)
    runs = store.runs(db, store.THREAD_RUNS, chat_id)
    chosen, wait = layers.next_chapter(rows, {}, runs, summaries_on=False, now=datetime.now(timezone.utc))
    if chosen is None:
        return "idle", wait, ""
    messages = chapters.eligible_in(path, chosen.lo, chosen.hi)
    if not messages:
        store.put_run(db, store.THREAD_RUNS, chat_id, chosen.row["id"], "done")
        return "done", None, ""
    budget = clients.input_budget("threads")
    people = people_of(api.ctx, chat_id, chosen, path, messages)
    live = [p for p in rows if p.row["state"] != "deleted"]
    chap_no = next((i for i, p in enumerate(live, 1) if p.row["id"] == chosen.row["id"]), 0)
    job.progress(sum(1 for p in live if (runs.get(p.row["id"]) or {}).get("state") == "done"), len(live),
                 f"Гл. {chap_no} · слово и нити")
    from . import diaglog

    on_shrink = (lambda b: clients.note_budget("threads", b)) if hasattr(clients, "note_budget") else None
    try:
        client = clients.get("threads")
        totals = await _run_chunks(api, chat_id, path, chosen, messages, people, client, job, budget,
                                   on_shrink=on_shrink, chap_no=chap_no)
    except PluginRefused as exc:
        diaglog.warn(api, "threads", "blocked", exc.message, chat_id=chat_id, chapter_no=chap_no)
        return "blocked", None, exc.message
    except ProviderError as exc:
        if exc.upstream_status == 429:
            await job.rate_wait(embeddings.RATE_WAIT)
            return "rate", None, ""
        diaglog.error(api, "threads", "fail", f"Глава {chap_no}: {summaries.failure_text(exc)}",
                      chat_id=chat_id, chapter_no=chap_no, error=summaries.failure_text(exc))
        res = _failed(db, chat_id, chosen, exc, runs)
        api.notify("threads", chat_id=chat_id)
        return res
    except AppError as exc:
        if exc.code == "no_connection":
            return "blocked", None, "нет подключения к модели для «Слова и нитей»"
        diaglog.error(api, "threads", "fail", f"Глава {chap_no}: {summaries.failure_text(exc)}",
                      chat_id=chat_id, chapter_no=chap_no, error=summaries.failure_text(exc))
        res = _failed(db, chat_id, chosen, exc, runs)
        api.notify("threads", chat_id=chat_id)
        return res
    except StructuredOutputError as exc:
        diaglog.error(api, "threads", "fail", f"Глава {chap_no}: {summaries.failure_text(exc)}",
                      chat_id=chat_id, chapter_no=chap_no, error=summaries.failure_text(exc))
        res = _failed(db, chat_id, chosen, exc, runs)
        api.notify("threads", chat_id=chat_id)
        return res
    diaglog.info(api, "threads", "ok",
                 f"Глава {chap_no}: новых={totals['new']}, обновлено={totals['changed']}",
                 chat_id=chat_id, chapter_no=chap_no)
    store.put_run(db, store.THREAD_RUNS, chat_id, chosen.row["id"], "done")
    api.notify("threads", chat_id=chat_id)
    return "done", None, ""


def _failed(db: Any, chat_id: str, chosen: chapters.Placed, exc: Exception,
            runs: dict[str, dict[str, Any]]) -> tuple[str, float | None, str]:
    store.put_run(db, store.THREAD_RUNS, chat_id, chosen.row["id"], "failed", summaries.failure_text(exc))
    tries = int((runs.get(chosen.row["id"]) or {}).get("tries") or 0) + 1
    return "done", summaries.retry_delay(tries) if tries < MAX_TRIES else None, ""


# -- the «Слово и нити» tab ----------------------------------------------------------------------------


def view(api: Any, chat_id: str, storage: Any) -> dict[str, Any]:
    """The records of the open branch grouped by who gave the word, plus step errors."""
    ctx = api.ctx
    path = ctx.chats.active_path(chat_id)
    number = {m["id"]: int(m["depth"]) + 1 for m in path}
    known = names(ctx, chat_id)
    people = [{"target": t["target"], "name": t["name"], "is_me": t["is_me"], "is_face": t["is_face"]}
              for t in layers.targets(ctx, chat_id, faces=True)]
    persona = persona_ids(ctx, chat_id)
    me_target = layers.persona_target(ctx, chat_id)
    states = store.states_for_path(ctx.db, chat_id, set(number))
    groups: dict[str, dict[str, Any]] = {}
    for row, state in on_branch(ctx.db, chat_id, set(number), deleted=True):
        who = me_target if row["who"] in persona else row["who"]
        group = groups.setdefault(who, {"who": who, "name": name_of(ctx, known, row["who"]), "is_me": who == me_target,
                                        "items": []})
        status = status_of(state)
        group["items"].append({
            "id": row["id"], "kind": row["kind"], "kind_label": kind_label(row["kind"]),
            "who": row["who"], "to_whom": row["to_whom"], "to_name": name_of(ctx, known, row["to_whom"]),
            "knows": knows_of(row, state), "knows_names": [name_of(ctx, known, k) for k in knows_of(row, state)],
            "quote": row["quote"], "message_id": row["message_id"] or "",
            "message_no": number.get(row["message_id"] or ""), "status": status, "status_label": STATUS_RU[status],
            "note": state["note"] if state else "", "importance": row["importance"], "locked": row["locked"],
            "lock_status": row["lock_status"], "pinned": row["pinned"], "is_secret": is_secret(row["kind"]),
            "deleted": row["deleted"], "by": row["made_by"],
            "history": [{"status": s["status"], "status_label": STATUS_RU.get(s["status"], s["status"]),
                         "note": s["note"], "by": s["by"], "created_at": s["created_at"],
                         "message_no": number.get(s["message_id"] or "")} for s in states.get(row["id"], [])]})
    order = {p["target"]: i for i, p in enumerate(people)}
    listed = sorted(groups.values(), key=lambda g: (order.get(g["who"], len(order)), g["name"]))
    live = [p for p in chapters.placed(store.chapter_rows(ctx.db, chat_id), path) if p.row["state"] != "deleted"]
    runs = store.runs(ctx.db, store.THREAD_RUNS, chat_id)
    runs_done = sum(1 for p in live if (runs.get(p.row["id"]) or {}).get("state") == "done")
    runs_failed = [{"chapter_id": p.row["id"], "number": i, "title": p.row["title"],
                    "error": runs[p.row["id"]]["error"], "tries": runs[p.row["id"]]["tries"]}
                   for i, p in enumerate(live, 1)
                   if (runs.get(p.row["id"]) or {}).get("state") == "failed"]
    return {"on": threads_on(api.settings), "quests_on": quests_on(api.settings), "groups": listed, "people": people,
            "suggestions": list(KIND_SUGGESTIONS),
            "kinds": [[k, KIND_RU[k]] for k in KINDS if k != "quest" or quests_on(api.settings)],
            "statuses": [[s, STATUS_RU[s]] for s in STATUSES], "undo": chapters.undo_label(storage),
            "runs_done": runs_done, "runs_total": len(live), "runs_failed": runs_failed}


def _need(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise AppError(f"Нужен {key}", code="bad_request")
    return value


def _record(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any]) -> dict[str, Any]:
    row = store.get_thread(api.ctx.db, _need(payload, "thread_id"))
    if row is None or row["chat_id"] != chat_id or row["anchor_id"] not in {m["id"] for m in path}:
        raise ThreadError("Такой записи нет на этой ветке")
    return row


def _person(api: Any, chat_id: str, value: Any, *, empty: bool = False) -> str:
    if empty and value in (None, ""):
        return ""
    targets = {t["target"] for t in layers.targets(api.ctx, chat_id, faces=True)} | persona_ids(api.ctx, chat_id)
    if not isinstance(value, str) or value not in targets:
        raise ThreadError("Такого участника в чате нет")
    return value


def _quote(payload: dict[str, Any]) -> str:
    text = payload.get("quote")
    if not isinstance(text, str) or len(text.strip()) < MIN_QUOTE:
        raise AppError("Пустая цитата", code="bad_request")
    return " ".join(text.split())[:MAX_QUOTE]


def _fields(api: Any, chat_id: str, payload: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    if "kind" in payload:
        kind = clean_kind(payload["kind"])
        if not kind:
            raise ThreadError("Укажите вид записи")
        out["kind"] = kind
    if "pinned" in payload:
        out["pinned"] = bool(payload["pinned"])
    if "quote" in payload:
        out["quote"] = _quote(payload)
        out["keywords"] = pieces.keywords(out["quote"])
    if "who" in payload:
        out["who"] = _person(api, chat_id, payload["who"])
    if "to_whom" in payload:
        out["to_whom"] = _person(api, chat_id, payload["to_whom"], empty=True)
    if "importance" in payload:
        if payload["importance"] not in (1, 2, 3):
            raise ThreadError("Важность: 1, 2 или 3")
        out["importance"] = payload["importance"]
    if "knows" in payload:
        if not isinstance(payload["knows"], list):
            raise AppError("knows: список", code="bad_request")
        out["knows"] = [_person(api, chat_id, k) for k in payload["knows"]]
    return out


def thread_edit(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any], storage: Any) -> None:
    """Editing quote/kind/who/pinned locks wording, NOT status lifecycle (`lock_status` stays as it was)."""
    row = _record(api, chat_id, path, payload)
    new = {**_fields(api, chat_id, payload, row), "locked": True, "updated_at": now_iso()}
    store.put_thread(api.ctx.db, new)
    chapters.log_thread(storage, "Изменить запись", before=row)


def thread_status(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any], storage: Any) -> None:
    """A status set by hand on this branch (keeps `lock_status` unchanged unless explicitly passed)."""
    db = api.ctx.db
    row = _record(api, chat_id, path, payload)
    status = payload.get("status")
    if status not in STATUSES:
        raise ThreadError("Нет такого статуса")
    states = store.states_for_path(db, chat_id, {m["id"] for m in path}).get(row["id"])
    state = states[0] if states else None
    note = payload.get("note") if isinstance(payload.get("note"), str) else ""
    made = store.put_state(db, chat_id, row["id"], chapters.fresh_anchor(path), status, knows_of(row, state),
                           by="hand", note=note.strip())
    if "lock_status" in payload:
        store.put_thread(db, {**row, "lock_status": bool(payload["lock_status"]), "updated_at": now_iso()})
    chapters.log_thread(storage, "Изменить статус", before=row, made_state=made)


def thread_lock(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any], storage: Any) -> None:
    row = _record(api, chat_id, path, payload)
    patch: dict[str, Any] = {"updated_at": now_iso()}
    if "locked" in payload:
        patch["locked"] = bool(payload.get("locked"))
    if "lock_status" in payload:
        patch["lock_status"] = bool(payload.get("lock_status"))
    store.put_thread(api.ctx.db, {**row, **patch})


def thread_status_lock(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any], storage: Any) -> None:
    row = _record(api, chat_id, path, payload)
    store.put_thread(api.ctx.db, {**row, "lock_status": bool(payload.get("locked", payload.get("lock_status"))),
                                  "updated_at": now_iso()})


def thread_delete(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any], storage: Any) -> None:
    row = _record(api, chat_id, path, payload)
    if row["deleted"]:
        raise ThreadError("Запись уже удалена")
    store.put_thread(api.ctx.db, {**row, "deleted": True, "updated_at": now_iso()})
    chapters.log_thread(storage, "Удалить запись", before=row)


def thread_restore(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any], storage: Any) -> None:
    row = _record(api, chat_id, path, payload)
    if not row["deleted"]:
        raise ThreadError("Эта запись не удалена")
    store.put_thread(api.ctx.db, {**row, "deleted": False, "updated_at": now_iso()})
    chapters.log_thread(storage, "Вернуть запись", before=row)


def thread_add(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any], storage: Any) -> None:
    """«+ Добавить» by hand: any free-form kind; wording locked, status remains auto-updatable."""
    kind = clean_kind(payload.get("kind"))
    if not kind:
        raise ThreadError("Укажите вид записи")
    who = _person(api, chat_id, payload.get("who"))
    to = _person(api, chat_id, payload.get("to_whom"), empty=True)
    quote = _quote(payload)
    number = payload.get("number")
    message = None
    if number not in (None, ""):
        message = next((m for m in path if isinstance(number, int) and chapters.number_of(m) == number), None)
        if message is None:
            raise ThreadError("Нет сообщения с таким номером на этой ветке")
    importance = payload.get("importance", 2)
    if importance not in (1, 2, 3):
        raise ThreadError("Важность: 1, 2 или 3")
    pinned = bool(payload.get("pinned")) or kind.casefold() in ("vow", "клятва", "принцип", "клятва / принцип")
    knows = [who] + ([to] if to and to != who else []) if is_secret(kind) else []
    row = store.new_thread(chat_id, kind, who, quote, message["id"] if message else chapters.fresh_anchor(path),
                           to_whom="" if to == who else to, knows=knows,
                           message_id=message["id"] if message else None, importance=importance,
                           keywords=pieces.keywords(quote), by="hand", locked=True, lock_status=False, pinned=pinned)
    store.put_thread(api.ctx.db, row)
    chapters.log_thread(storage, "Добавить запись", created=row["id"])
