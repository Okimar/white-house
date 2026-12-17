"""«Развитие персонажа» and «Сейчас:» lines for lorebook bubbles.

The card NEVER changes and the lorebook NEVER changes. What changes is kept per chat and per branch:
  * A development layer per character of the chat (and the user's persona): «how this character is NOW»
    (relationships, what happened, new traits), placed right after that character's card (`Extra(place="after_card")`).
  * A «Сейчас: …» line per lorebook bubble: appended to the bubble's text ONLY when that bubble was chosen for this
    reply, through `prompt_input.lore_rewritten`.

v2 fixes:
  * `plan()` considers ALL chat members who EITHER participated in the chapter OR are mentioned in its text (and
    the persona), so silent/mentioned characters no longer get skipped.
  * Adaptive input budget & shrink-on-overflow via `summaries.ask_with_shrink` + `clients.input_budget("development")`.
  * `view()` exposes `runs_done`, `runs_total`, and `runs_failed` so errors are visible in the UI.
  * `refresh()` clears failed (or all) chapter runs and wakes the job when the user clicks «Обновить развитие».
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import re
from typing import Any

from tavern.core import retrieval
from tavern.core.assembly import Extra
from tavern.core.llm import StructuredOutputError
from tavern.core.prompt import estimate_tokens
from tavern.errors import AppError, NotFound
from tavern.plugins.manager import PluginRefused
from tavern.providers.base import ProviderError
from tavern.services import cast, character_tree, embeddings, lorebooks

from . import chapters, prompts, store, summaries

DEV, NOW = "development", "now_line"
DEV_DROP_RANK = 60
COMPRESS_OVER = 1.3
MAX_TRIES = 3
MAX_ENTRIES = 12
SCENE_TOKENS = 4000
MAX_TEXT = 8000


class LayerError(AppError):
    code = "memory_layer"
    status = 409


def development_on(settings: dict[str, Any]) -> bool:
    return bool(settings.get("development"))


def lines_on(settings: dict[str, Any]) -> bool:
    return bool(settings.get("now_lines"))


def dev_tokens(settings: dict[str, Any]) -> int:
    return max(100, int(settings.get("dev_tokens") or 450))


# -- who has a layer -------------------------------------------------------------------------------


def persona_target(ctx: Any, chat_id: str) -> str:
    me = cast.me(ctx, chat_id)
    return me["character_id"] if me else "user"


def targets(ctx: Any, chat_id: str, *, faces: bool = False) -> list[dict[str, Any]]:
    """Who of the chat may have a layer: its characters, then the user's persona («Я»); with `faces`, side characters."""
    out = [{"target": m["character_id"], "name": m["name"], "is_me": False, "is_face": False}
           for m in ctx.members.list(chat_id) if not m["is_me"]]
    me = cast.me(ctx, chat_id)
    out.append({"target": me["character_id"] if me else "user", "name": cast.user_name(ctx, chat_id), "is_me": True,
                "is_face": False})
    if faces:
        from . import faces as side_faces

        out.extend(side_faces.people(ctx, chat_id))
    return out


def _card(ctx: Any, target: str) -> tuple[str, str]:
    """(name, the card's short description) of a character; ('', '') when there is no such card."""
    try:
        character = ctx.characters.get(target)
    except NotFound:
        return "", ""
    data = character.get("data") or {}
    return character["name"], " ".join(str(data.get("description") or "").split())


# -- the prompt (inside the reply, no request) -----------------------------------------------------


def collect(api: Any, job: Any, history: list[dict[str, Any]]) -> tuple[list[Extra], dict[str, str]]:
    """Collect development layer extras and «Сейчас:» line map without mutating `prompt` (for cache snapshotting)."""
    settings = api.settings
    prompt = job.prompt_input
    db = api.ctx.db
    chat_id = job.chat["id"]
    path_ids = {m["id"] for m in history}
    dev_extras: list[Extra] = []
    if development_on(settings):
        layers = store.anchored_for_path(db, chat_id, DEV, path_ids)
        flags = store.member_flags(db, chat_id)
        if layers:
            sent_persona = False
            for member in prompt.members:
                row = layers.get(member.character_id)
                if row is None or not row["text"].strip() or flags.get(member.character_id, {}).get("no_layer"):
                    continue
                sent_persona = sent_persona or member.is_me
                dev_extras.append(layer_extra(member.name, member.character_id, row["text"], "after_card"))
            row = layers.get("user")
            if not sent_persona and row is not None and row["text"].strip() and \
                    not any(m.is_me for m in prompt.members) and not flags.get("user", {}).get("no_layer"):
                dev_extras.append(layer_extra(prompt.user_name, "", row["text"], "memory", source="user"))
    now_lines: dict[str, str] = {}
    if lines_on(settings):
        lines = store.anchored_for_path(db, chat_id, NOW, path_ids)
        now_lines = {bid: row["text"].strip() for bid, row in lines.items() if row and row["text"].strip()}
    return dev_extras, now_lines


def apply_collected(prompt: Any, dev_extras: list[Extra], now_lines: dict[str, str]) -> None:
    """Apply previously collected development extras and «Сейчас:» lines to `prompt`."""
    for extra in dev_extras:
        prompt.extras.append(extra)
    if now_lines and prompt.lore:
        for found in prompt.lore:
            block_id = found.block["id"]
            text = now_lines.get(block_id)
            if not text:
                continue
            base = prompt.lore_rewritten.get(block_id, found.block["content"])
            prompt.lore_rewritten[block_id] = f"{base.rstrip()}\nСейчас: {text}"


def contribute(api: Any, job: Any, history: list[dict[str, Any]]) -> None:
    """Development layers after the cards and «Сейчас:» lines on the chosen lorebook bubbles."""
    dev_extras, now_lines = collect(api, job, history)
    apply_collected(job.prompt_input, dev_extras, now_lines)


def layer_extra(name: str, owner: str, text: str, place: str, *, source: str = "") -> Extra:
    return Extra(text=f"[{name} сейчас — развитие по ходу истории; где расходится с карточкой, верно это]\n{text.strip()}",
                 source=f"plugin:memory:dev:{source or owner}", label=f"Развитие: {name}", place=place, owner=owner,
                 drop_rank=DEV_DROP_RANK)


def add_now_lines(prompt: Any, lines: dict[str, dict[str, Any]]) -> int:
    """Append each chosen lorebook bubble's «Сейчас:» line to its text for this reply only."""
    count = 0
    for found in prompt.lore:
        block_id = found.block["id"]
        row = lines.get(block_id)
        if row is None or not row["text"].strip():
            continue
        base = prompt.lore_rewritten.get(block_id, found.block["content"])
        prompt.lore_rewritten[block_id] = f"{base.rstrip()}\nСейчас: {row['text'].strip()}"
        count += 1
    return count


# -- the job step ----------------------------------------------------------------------------------


def next_chapter(rows: list[chapters.Placed], sums: dict[str, dict[str, Any]], runs: dict[str, dict[str, Any]], *,
                 summaries_on: bool, now: Any) -> tuple[chapters.Placed | None, float | None]:
    """(the next chapter for the step, or None; seconds until a failed one may be retried)."""
    for p in rows:
        if p.row["state"] == "deleted":
            continue
        run = runs.get(p.row["id"])
        if run is not None and run["state"] == "done":
            continue
        if run is not None and run["state"] == "failed":
            if run["tries"] >= MAX_TRIES:
                continue
            left = summaries.retry_in(run, now)
            if left > 0:
                return None, left
        if summaries_on and p.row["id"] not in sums and p.row["state"] != "failed":
            return None, None
        return p, None
    return None, None


def scene_text(path: list[dict[str, Any]], p: chapters.Placed, sums: dict[str, dict[str, Any]]) -> str:
    summary = sums.get(p.row["id"])
    if summary is not None and summary["text"].strip():
        return summary["text"].strip()
    lines = prompts.chapter_lines(chapters.eligible_in(path, p.lo, p.hi), max_tokens=SCENE_TOKENS)
    return prompts.shorten("\n".join(lines), SCENE_TOKENS)


def chapter_entries(ctx: Any, chat_id: str, text: str, old: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Lorebook bubbles of the chat's books that the chapter's text mentions by their keywords."""
    members = [m["character_id"] for m in ctx.members.list(chat_id)]
    book_ids = lorebooks.active_books(ctx, chat_id, members)
    if not book_ids:
        return []
    found: list[tuple[int, dict[str, Any]]] = []
    for blocks in ctx.blocks.for_owners(book_ids).values():
        for block in blocks:
            if block.get("mode") == "off" or (old.get(block["id"]) or {}).get("locked"):
                continue
            hits = retrieval.keyword_hits(block, text)
            if hits:
                found.append((hits, block))
    found.sort(key=lambda item: -item[0])
    return [block for _, block in found[:MAX_ENTRIES]]


MAX_PEOPLE_PER_CALL = 2
MAX_ENTRIES_PER_CALL = 4
_GARBAGE_RE = re.compile(
    r"(?:без\s+изменений|не\s+изменил\w*|нет\s+изменений|изменений\s+нет|ничего\s+не\s+изменилось|"
    r"остаётся\s+прежн\w*|unchanged|no\s+(?:significant\s+)?changes?|\(none\)|пусто)",
    re.IGNORECASE,
)


def _is_garbage_layer(text: str, old: str = "") -> bool:
    """Reject placeholder / truncated-artifact / tiny garbage layers so old valid state is never overwritten."""
    clean = " ".join((text or "").split()).strip()
    if len(clean) < 15:
        return True
    if "[...]" in clean:
        return True
    if len(clean) < 160 and _GARBAGE_RE.search(clean):
        return True
    return False


def _name_hits(name: str, text: str) -> int:
    """Count exact case-insensitive word-boundary mentions of `name` (or its main token >= 4 chars) in `text`."""
    if not name or not text:
        return 0
    clean = name.strip()
    if not clean:
        return 0
    hits = len(re.findall(r"(?<!\w)" + re.escape(clean) + r"(?!\w)", text, re.IGNORECASE))
    if hits:
        return hits
    parts = [w for w in re.split(r"\s+", clean) if len(w) >= 4]
    if parts:
        return len(re.findall(r"(?<!\w)" + re.escape(parts[0]) + r"(?!\w)", text, re.IGNORECASE))
    return 0


def plan(api: Any, chat_id: str, path: list[dict[str, Any]], p: chapters.Placed,
         sums: dict[str, dict[str, Any]]) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """(scene, people, entries) of one chapter's request. Reads ONLY layers anchored strictly BEFORE chapter `p`."""
    from . import faces as side_faces

    ctx = api.ctx
    db = ctx.db
    settings = api.settings
    path_ids = {m["id"] for m in path}
    before_ids = {m["id"] for m in path[:p.lo]}
    scene = scene_text(path, p, sums)
    chapter_body = "\n".join(m.get("content") or "" for m in chapters.eligible_in(path, p.lo, p.hi))
    people: list[dict[str, Any]] = []
    if development_on(settings):
        flags = store.member_flags(db, chat_id)
        prev_layers = store.anchored_for_path(db, chat_id, DEV, before_ids)
        curr_layers = store.anchored_for_path(db, chat_id, DEV, path_ids)
        persona = persona_target(ctx, chat_id)
        candidate_targets: list[str] = []
        for target in p.row["participants"]:
            t_id = persona if target == "user" else target
            if t_id not in candidate_targets:
                candidate_targets.append(t_id)
        # Include any chat member explicitly named in the summary or mentioned >= 2 times in the chapter body
        for member in ctx.members.list(chat_id):
            cid = member["character_id"]
            if cid not in candidate_targets and (
                _name_hits(member["name"], scene) >= 1 or _name_hits(member["name"], chapter_body) >= 2
            ):
                candidate_targets.append(cid)
        user_name = cast.user_name(ctx, chat_id)
        if persona not in candidate_targets and (
            _name_hits(user_name, scene) >= 1 or _name_hits(user_name, chapter_body) >= 2
        ):
            candidate_targets.append(persona)
        for target in candidate_targets:
            if flags.get(target, {}).get("no_layer") or (curr_layers.get(target) or {}).get("locked"):
                continue
            if target == "user":
                name, card = user_name, ""
            else:
                name, card = _card(ctx, target)
            if not name or any(x["target"] == target for x in people):
                continue
            people.append({"code": f"C{len(people) + 1}", "target": target, "name": name, "card": card,
                           "old": (prev_layers.get(target) or {}).get("text", "")})
        for face in side_faces.named_in(ctx, chat_id, chapter_body):
            who = side_faces.target(face["id"])
            if flags.get(who, {}).get("no_layer") or (curr_layers.get(who) or {}).get("locked"):
                continue
            people.append({"code": f"C{len(people) + 1}", "target": who, "name": face["name"], "card": face["card"],
                           "old": (prev_layers.get(who) or {}).get("text", "")})
    entries: list[dict[str, Any]] = []
    if lines_on(settings):
        prev_now = store.anchored_for_path(db, chat_id, NOW, before_ids)
        curr_now = store.anchored_for_path(db, chat_id, NOW, path_ids)
        source = scene + "\n" + chapter_body
        for i, block in enumerate(chapter_entries(ctx, chat_id, source, curr_now), 1):
            entries.append({"code": f"E{i}", "block_id": block["id"], "title": block.get("title") or "",
                            "text": block.get("content") or "", "old": (prev_now.get(block["id"]) or {}).get("text", "")})
    return scene, people, entries


async def make(llm: Any, scene: str, people: list[dict[str, Any]], entries: list[dict[str, Any]],
               target: int, *, budget: int = prompts.MAX_INPUT_TOKENS,
               on_shrink: Any = None, on_progress: Any = None) -> tuple[dict[str, str], dict[str, str]]:
    """Batched (<= 2 chars/call) development update with anti-garbage filtering and self-compression."""
    from tavern.core.llm import is_context_overflow

    # Batch into <= MAX_PEOPLE_PER_CALL so JSON responses never truncate mid-string on small models
    if len(people) > MAX_PEOPLE_PER_CALL or len(entries) > MAX_ENTRIES_PER_CALL:
        merged_layers: dict[str, str] = {}
        merged_lines: dict[str, str] = {}
        p_batches = [people[i:i + MAX_PEOPLE_PER_CALL] for i in range(0, len(people), MAX_PEOPLE_PER_CALL)] or [[]]
        e_batches = [entries[i:i + MAX_ENTRIES_PER_CALL] for i in range(0, len(entries), MAX_ENTRIES_PER_CALL)]
        total_b = len(p_batches) + (len(e_batches) if entries and people else max(0, len(e_batches) - 1))
        done_b = 0
        for pb in p_batches:
            done_b += 1
            if on_progress is not None and pb:
                names_str = ", ".join(x["name"] for x in pb)
                on_progress(f"персонажи: {names_str} ({done_b}/{total_b})")
            eb = e_batches.pop(0) if (e_batches and not people) else []
            l_part, n_part = await make(llm, scene, pb, eb, target, budget=budget, on_shrink=on_shrink)
            merged_layers.update(l_part)
            merged_lines.update(n_part)
        for eb in e_batches:
            done_b += 1
            if on_progress is not None:
                on_progress(f"лорбук «Сейчас:» ({done_b}/{total_b})")
            _, n_part = await make(llm, scene, [], eb, target, budget=budget, on_shrink=on_shrink)
            merged_lines.update(n_part)
        return merged_layers, merged_lines

    current_budget = max(prompts.EMERGENCY_MIN_TOKENS, int(budget or prompts.MAX_INPUT_TOKENS))
    note = ""
    source = scene
    layers_map: dict[str, str] = {}
    lines_map: dict[str, str] = {}
    shrink_left = 5
    attempt = 0
    while attempt < 2:
        messages, source = prompts.layer_messages(scene, people, entries, target, note, max_tokens=current_budget)
        try:
            value = await llm.generate_json(messages, schema=prompts.LAYER_SCHEMA)
        except ProviderError as exc:
            if is_context_overflow(exc) and shrink_left > 0 and current_budget > prompts.EMERGENCY_MIN_TOKENS:
                current_budget = max(prompts.EMERGENCY_MIN_TOKENS, current_budget // 2)
                shrink_left -= 1
                if on_shrink is not None:
                    on_shrink(current_budget)
                continue
            if is_context_overflow(exc) and (len(people) > 1 or (people and entries) or len(entries) > 1):
                merged_layers = {}
                merged_lines = {}
                if len(people) > 1:
                    mid = len(people) // 2
                    l1, n1 = await make(llm, scene, people[:mid], entries, target, budget=current_budget, on_shrink=on_shrink)
                    l2, n2 = await make(llm, scene, people[mid:], [], target, budget=current_budget, on_shrink=on_shrink)
                    merged_layers.update(l1)
                    merged_layers.update(l2)
                    merged_lines.update(n1)
                    merged_lines.update(n2)
                    return merged_layers, merged_lines
                if people and entries:
                    l1, _ = await make(llm, scene, people, [], target, budget=current_budget, on_shrink=on_shrink)
                    _, n2 = await make(llm, scene, [], entries, target, budget=current_budget, on_shrink=on_shrink)
                    return l1, n2
                mid = len(entries) // 2
                _, n1 = await make(llm, scene, [], entries[:mid], target, budget=current_budget, on_shrink=on_shrink)
                _, n2 = await make(llm, scene, [], entries[mid:], target, budget=current_budget, on_shrink=on_shrink)
                merged_lines.update(n1)
                merged_lines.update(n2)
                return merged_layers, merged_lines
            raise
        layers_map = _pick(people, value.get("layers") or [], "who", "text")
        lines_map = _pick(entries, value.get("now_lines") or [], "entry", "line")
        note = next((prompts.wrong_language(t, source) for t in [*layers_map.values(), *lines_map.values()]
                     if prompts.wrong_language(t, source)), "")
        if not note:
            break
        attempt += 1
    else:
        raise summaries.Refused(f"Модель дважды ответила неподходяще: {note}")
    out_layers: dict[str, str] = {}
    for person in people:
        text = layers_map.get(person["code"], "").strip()
        if not text or _is_garbage_layer(text, person["old"]):
            continue
        if estimate_tokens(text) > target * COMPRESS_OVER:
            try:
                value = await llm.generate_json(
                    prompts.compress_messages(person["name"], prompts.shorten(text, max(200, current_budget - 200)), target),
                    schema=prompts.COMPRESS_SCHEMA,
                )
                shorter = str(value.get("text") or "").strip()
                if shorter and not prompts.wrong_language(shorter, source) and not _is_garbage_layer(shorter):
                    text = shorter
            except ProviderError:
                pass
            text = prompts.cut_to(text, int(target * COMPRESS_OVER))
        out_layers[person["target"]] = text[:MAX_TEXT]
    out_lines: dict[str, str] = {}
    for entry in entries:
        line = lines_map.get(entry["code"], "").strip()
        if line.casefold().startswith("сейчас:"):
            line = line[len("сейчас:"):].strip()
        if line and not _is_garbage_layer(line):
            out_lines[entry["block_id"]] = line[:prompts.NOW_LINE_MAX_CHARS]
    return out_layers, out_lines


def _pick(items: list[dict[str, Any]], answer: list[Any], key: str, field: str) -> dict[str, str]:
    codes = {i["code"].casefold(): i["code"] for i in items}
    for i in items:
        codes.setdefault((i.get("name") or i.get("title") or "").casefold(), i["code"])
    out: dict[str, str] = {}
    for item in answer:
        if not isinstance(item, dict):
            continue
        code = codes.get(str(item.get(key) or "").strip().casefold())
        if code and isinstance(item.get(field), str):
            out[code] = item[field]
    return out


async def step(api: Any, chat_id: str, path: list[dict[str, Any]], job: Any, clients: Any,
               ) -> tuple[str, float | None, str]:
    """Step 6 of the job: update development layers and «Сейчас:» lines for the next closed chapter."""
    settings = api.settings
    if not (development_on(settings) or lines_on(settings)):
        return "idle", None, ""
    ctx = api.ctx
    db = ctx.db
    rows = chapters.placed(store.chapter_rows(db, chat_id), path)
    sums = store.current_summaries(db, chat_id)
    runs = store.layer_runs(db, chat_id)
    chosen, wait = next_chapter(rows, sums, runs, summaries_on=bool(settings.get("summaries")), now=datetime.now(timezone.utc))
    if chosen is None:
        return "idle", wait, ""
    scene, people, entries = plan(api, chat_id, path, chosen, sums)
    if not people and not entries:
        store.put_layer_run(db, chat_id, chosen.row["id"], "done")
        return "done", None, ""
    from . import diaglog

    live = [p for p in rows if p.row["state"] != "deleted"]
    chap_no = next((i for i, p in enumerate(live, 1) if p.row["id"] == chosen.row["id"]), 0)
    done_n = sum(1 for p in live if (runs.get(p.row["id"]) or {}).get("state") == "done")
    target = dev_tokens(settings)
    budget = clients.input_budget("development")
    names_preview = ", ".join(x["name"] for x in people[:3]) + (f" (+{len(people) - 3})" if len(people) > 3 else "")
    diaglog.set_activity(
        api, chat_id, stage="layers", chapter_id=chosen.row["id"], chapter_no=chap_no,
        chapter_title=chosen.row.get("title") or "",
        detail=f"Глава {chap_no}: {names_preview or 'лорбук'}", budget=budget,
    )
    job.progress(done_n, len(live), f"Гл. {chap_no} · развитие")
    diaglog.info(api, "layers", "start", f"Развитие главы {chap_no}: {names_preview or 'лорбук'}",
                 chat_id=chat_id, chapter_id=chosen.row["id"], chapter_no=chap_no, people=len(people), entries=len(entries))

    def _on_progress(detail: str) -> None:
        diaglog.set_activity(api, chat_id, stage="layers", chapter_id=chosen.row["id"], chapter_no=chap_no, detail=detail)
        job.progress(done_n, len(live), f"Гл. {chap_no} · {detail}")

    on_shrink = (lambda b: clients.note_budget("development", b)) if hasattr(clients, "note_budget") else None
    try:
        client = clients.get("development")
        try:
            layers_out, lines_out = await job.step(
                lambda: make(client, scene, people, entries, target, budget=budget,
                             on_shrink=on_shrink, on_progress=_on_progress))
        except TypeError:  # tests monkeypatching `layers.make` with older signature
            try:
                layers_out, lines_out = await job.step(lambda: make(client, scene, people, entries, target, budget=budget))
            except TypeError:
                layers_out, lines_out = await job.step(lambda: make(client, scene, people, entries, target))
    except PluginRefused as exc:
        diaglog.warn(api, "layers", "blocked", exc.message, chat_id=chat_id, chapter_no=chap_no)
        return "blocked", None, exc.message
    except ProviderError as exc:
        if exc.upstream_status == 429:
            await job.rate_wait(embeddings.RATE_WAIT)
            return "rate", None, ""
        res = _failed(db, chat_id, chosen, exc, runs)
        diaglog.error(api, "layers", "fail", f"Глава {chap_no}: {summaries.failure_text(exc)}",
                      chat_id=chat_id, chapter_no=chap_no, error=summaries.failure_text(exc))
        api.notify("layers", chat_id=chat_id)
        return res
    except AppError as exc:
        if exc.code == "no_connection":
            diaglog.warn(api, "layers", "blocked", "нет подключения к модели для развития", chat_id=chat_id)
            return "blocked", None, "нет подключения к модели для развития"
        res = _failed(db, chat_id, chosen, exc, runs)
        diaglog.error(api, "layers", "fail", f"Глава {chap_no}: {summaries.failure_text(exc)}",
                      chat_id=chat_id, chapter_no=chap_no, error=summaries.failure_text(exc))
        api.notify("layers", chat_id=chat_id)
        return res
    except StructuredOutputError as exc:
        res = _failed(db, chat_id, chosen, exc, runs)
        diaglog.error(api, "layers", "fail", f"Глава {chap_no}: {summaries.failure_text(exc)}",
                      chat_id=chat_id, chapter_no=chap_no, error=summaries.failure_text(exc))
        api.notify("layers", chat_id=chat_id)
        return res
    anchor = chosen.row["last_id"]
    old = {p["target"]: p["old"] for p in people}
    saved_layers = saved_lines = 0
    for who, text in layers_out.items():
        if text != old.get(who):
            store.put_anchored(db, chat_id, DEV, who, text, anchor, by="auto", made_from=chosen.row["id"])
            saved_layers += 1
    old_lines = {e["block_id"]: e["old"] for e in entries}
    for block_id, line in lines_out.items():
        if line != old_lines.get(block_id):
            store.put_anchored(db, chat_id, NOW, block_id, line, anchor, by="auto", made_from=chosen.row["id"])
            saved_lines += 1
    store.put_layer_run(db, chat_id, chosen.row["id"], "done")
    diaglog.info(api, "layers", "ok", f"Развитие главы {chap_no} готово (слоёв: {saved_layers}, строк: {saved_lines})",
                 chat_id=chat_id, chapter_no=chap_no, saved_layers=saved_layers, saved_lines=saved_lines)
    api.notify("layers", chat_id=chat_id)
    return "done", None, ""


def _failed(db: Any, chat_id: str, chosen: chapters.Placed, exc: Exception,
            runs: dict[str, dict[str, Any]]) -> tuple[str, float | None, str]:
    store.put_layer_run(db, chat_id, chosen.row["id"], "failed", summaries.failure_text(exc))
    tries = int((runs.get(chosen.row["id"]) or {}).get("tries") or 0) + 1
    return "done", summaries.retry_delay(tries) if tries < MAX_TRIES else None, ""


# -- the «Развитие» tab ------------------------------------------------------------------------------


def view(api: Any, chat_id: str, storage: Any) -> dict[str, Any]:
    """The layers, «Сейчас:» lines, and step status/errors of the open branch."""
    ctx = api.ctx
    db = ctx.db
    path = ctx.chats.active_path(chat_id)
    path_ids = {m["id"] for m in path}
    flags = store.member_flags(db, chat_id)
    layers = store.anchored_for_path(db, chat_id, DEV, path_ids)
    ver_counts: dict[str, int] = {}
    for r in db.fetchall("SELECT target, anchor_id FROM p_memory_texts WHERE chat_id = ? AND kind = ?", (chat_id, DEV)):
        if r["anchor_id"] in path_ids:
            ver_counts[r["target"]] = ver_counts.get(r["target"], 0) + 1
    members = []
    for who in targets(ctx, chat_id, faces=True):
        row = layers.get(who["target"])
        members.append({**who, "no_layer": bool(flags.get(who["target"], {}).get("no_layer")),
                        "text": row["text"] if row else "", "by": row["by"] if row else "",
                        "locked": bool(row and row["locked"]), "id": row["id"] if row else "",
                        "versions_count": ver_counts.get(who["target"], 0)})
    lines = []
    for block_id, row in store.anchored_for_path(db, chat_id, NOW, path_ids).items():
        if not row["text"].strip():
            continue
        try:
            block = ctx.blocks.get(block_id)
            book = ctx.lorebooks.get(block["owner_id"])["name"] if ctx.lorebooks.exists(block["owner_id"]) else ""
        except NotFound:
            continue
        lines.append({"block_id": block_id, "title": block.get("title") or "", "book": book, "line": row["text"],
                      "locked": row["locked"], "by": row["by"], "id": row["id"]})
    lines.sort(key=lambda x: (x["book"], x["title"]))
    live = [p for p in chapters.placed(store.chapter_rows(db, chat_id), path) if p.row["state"] != "deleted"]
    runs = store.layer_runs(db, chat_id)
    runs_done = sum(1 for p in live if (runs.get(p.row["id"]) or {}).get("state") == "done")
    runs_failed = [{"chapter_id": p.row["id"], "number": i, "title": p.row["title"],
                    "error": runs[p.row["id"]]["error"], "tries": runs[p.row["id"]]["tries"]}
                   for i, p in enumerate(live, 1)
                   if (runs.get(p.row["id"]) or {}).get("state") == "failed"]
    return {"development_on": development_on(api.settings), "now_on": lines_on(api.settings), "members": members,
            "now_lines": lines, "undo": chapters.undo_label(storage), "dev_tokens": dev_tokens(api.settings),
            "runs_done": runs_done, "runs_total": len(live), "runs_failed": runs_failed}


def refresh(api: Any, chat_id: str, payload: dict[str, Any]) -> int:
    """Reset failed (or all) development runs. Full rebuild (`all=True`) also clears unlocked auto layers."""
    only_failed = not bool(payload.get("all"))
    db = api.ctx.db
    if not only_failed:
        db.execute(
            f"DELETE FROM {store.TEXTS} WHERE chat_id = ? AND kind IN (?, ?) AND locked = 0 AND made_by = 'auto'",
            (chat_id, DEV, NOW),
        )
    return store.reset_runs(db, store.LAYER_RUNS, chat_id, only_failed=only_failed)


def _need(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise AppError(f"Нужен {key}", code="bad_request")
    return value


def _body(payload: dict[str, Any]) -> str:
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip():
        raise AppError("Пустой текст", code="bad_request")
    return text.strip()[:MAX_TEXT]


def _target(ctx: Any, chat_id: str, payload: dict[str, Any]) -> str:
    target = _need(payload, "target")
    if not any(t["target"] == target for t in targets(ctx, chat_id, faces=True)):
        raise AppError("Такого участника в чате нет", code="not_found", status=404)
    return target


def _anchor(current: dict[str, Any] | None, path: list[dict[str, Any]]) -> str:
    if current is not None and current["anchor_id"]:
        return current["anchor_id"]
    return fresh_anchor(path)


fresh_anchor = chapters.fresh_anchor


def layer_edit(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any], storage: Any) -> None:
    db = api.ctx.db
    target = _target(api.ctx, chat_id, payload)
    text = _body(payload)
    versions = store.anchored_versions(db, chat_id, DEV, target, {m["id"] for m in path})
    made = store.put_anchored(db, chat_id, DEV, target, text, _anchor(versions[0] if versions else None, path),
                              by="hand", locked=True)
    chapters.log_text(storage, "Изменить развитие", made)


def layer_lock(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any], storage: Any) -> None:
    db = api.ctx.db
    target = _target(api.ctx, chat_id, payload)
    versions = store.anchored_versions(db, chat_id, DEV, target, {m["id"] for m in path})
    if not versions:
        raise LayerError("Развития ещё нет")
    store.set_text_lock(db, versions[0]["id"], bool(payload.get("locked")))


def layer_restore(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any], storage: Any) -> None:
    db = api.ctx.db
    target = _target(api.ctx, chat_id, payload)
    row = next((r for r in store.anchored_versions(db, chat_id, DEV, target, {m["id"] for m in path})
                if r["id"] == payload.get("text_id")), None)
    if row is None:
        raise LayerError("Такой версии развития нет на этой ветке")
    made = store.put_anchored(db, chat_id, DEV, target, row["text"], row["anchor_id"], by="hand", locked=True,
                              made_from=row["made_from"])
    chapters.log_text(storage, "Вернуть версию развития", made)


def layer_versions(api: Any, chat_id: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    target = _target(api.ctx, chat_id, payload)
    path_ids = {m["id"] for m in api.ctx.chats.active_path(chat_id)}
    return [{k: v[k] for k in ("id", "text", "by", "locked", "created_at")}
            for v in store.anchored_versions(api.ctx.db, chat_id, DEV, target, path_ids)]


def transfer_chats(api: Any, chat_id: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    ctx = api.ctx
    target = _target(ctx, chat_id, payload)
    persona = target == persona_target(ctx, chat_id)
    if persona:
        ids = [c["id"] for c in ctx.chats.list_chats(limit=500)]
    elif target.startswith(store.FACE_PREFIX):
        ids = [link["chat_id"] for link in store.face_links(ctx.db, face_id=target[len(store.FACE_PREFIX):])]
    else:
        ids = [r["chat_id"] for r in ctx.db.fetchall(
            "SELECT DISTINCT cm.chat_id FROM chat_members cm JOIN chats c ON c.id = cm.chat_id "
            "WHERE cm.character_id = ? ORDER BY c.updated_at DESC", (target,))]
    out = []
    for other in ids:
        if other == chat_id:
            continue
        chat = ctx.chats.get_chat(other)
        out.append({"chat_id": other, "title": chat["title"] or "Без названия", "has_messages": bool(chat["leaf_id"]),
                    "memory": store.is_enabled(ctx.db, other)})
    return out


def transfer(api: Any, chat_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    ctx = api.ctx
    db = ctx.db
    target = _target(ctx, chat_id, payload)
    to_chat = _need(payload, "to_chat_id")
    if to_chat == chat_id:
        raise LayerError("Это тот же чат")
    other = ctx.chats.get_chat(to_chat)
    path_ids = {m["id"] for m in ctx.chats.active_path(chat_id)}
    versions = store.anchored_versions(db, chat_id, DEV, target, path_ids)
    if not versions or not versions[0]["text"].strip():
        raise LayerError("Переносить нечего: развития ещё нет")
    other_path = ctx.chats.active_path(to_chat) if other["leaf_id"] else []
    if not other_path:
        raise LayerError("В том чате ещё нет сообщений")
    if target == persona_target(ctx, chat_id):
        to_target = persona_target(ctx, to_chat)
    elif any(m["character_id"] == target for m in ctx.members.list(to_chat)):
        to_target = target
    elif target.startswith(store.FACE_PREFIX) and any(
            link["chat_id"] == to_chat for link in store.face_links(db, face_id=target[len(store.FACE_PREFIX):])):
        to_target = target
    else:
        raise LayerError("Этого персонажа нет в том чате")
    store.put_anchored(db, to_chat, DEV, to_target, versions[0]["text"], fresh_anchor(other_path), by="transfer",
                       made_from=f"chat:{chat_id}")
    api.notify("layers", chat_id=to_chat)
    return {"to_chat_id": to_chat, "title": other["title"], "memory": store.is_enabled(db, to_chat)}


def _line(db: Any, chat_id: str, path: list[dict[str, Any]], block_id: str) -> dict[str, Any] | None:
    versions = store.anchored_versions(db, chat_id, NOW, block_id, {m["id"] for m in path})
    return versions[0] if versions else None


def now_edit(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any], storage: Any) -> None:
    db = api.ctx.db
    block_id = _need(payload, "block_id")
    try:
        api.ctx.blocks.get(block_id)
    except NotFound:
        raise LayerError("Такого пузыря в лорбуке нет") from None
    text = _body(payload)[:prompts.NOW_LINE_MAX_CHARS]
    if text.casefold().startswith("сейчас:"):
        text = text[len("сейчас:"):].strip()
    made = store.put_anchored(db, chat_id, NOW, block_id, text, _anchor(_line(db, chat_id, path, block_id), path),
                              by="hand", locked=True)
    chapters.log_text(storage, "Изменить строку «Сейчас:»", made)


def now_delete(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any], storage: Any) -> None:
    db = api.ctx.db
    block_id = _need(payload, "block_id")
    current = _line(db, chat_id, path, block_id)
    if current is None or not current["text"].strip():
        raise LayerError("Такой строки нет")
    made = store.put_anchored(db, chat_id, NOW, block_id, "", _anchor(current, path), by="hand")
    chapters.log_text(storage, "Удалить строку «Сейчас:»", made)


async def now_write(api: Any, chat_id: str, path: list[dict[str, Any]], payload: dict[str, Any]) -> dict[str, Any]:
    ctx = api.ctx
    block_id = _need(payload, "block_id")
    current = _line(ctx.db, chat_id, path, block_id)
    if current is None or not current["text"].strip():
        raise LayerError("Такой строки нет")
    try:
        block = ctx.blocks.get(block_id)
    except NotFound:
        raise LayerError("Такого пузыря в лорбуке нет") from None
    if not ctx.lorebooks.exists(block["owner_id"]):
        raise LayerError("Это не пузырь лорбука")
    await asyncio.to_thread(ctx.backups.before, "memory-now-line")
    content = f"{(block.get('content') or '').rstrip()}\nСейчас: {current['text'].strip()}".lstrip("\n")
    updated = await character_tree.update_block(ctx, block_id, {"content": content})
    store.put_anchored(ctx.db, chat_id, NOW, block_id, "", _anchor(current, path), by="lorebook")
    return {"block_id": block_id, "content": updated["content"]}
