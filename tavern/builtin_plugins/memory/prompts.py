"""Texts for the small-model tasks of the memory (pure: no database, no network).

Tasks answered as JSON through `LLMClient.generate_json` (core/structured.py checks the shape):
  * a chapter's summary: `{"title": str, "gist": str, "summary": str}` (plus chunked map-reduce for long chapters);
  * «Сюжет до сих пор»: `{"plot": str}`, 300-500 tokens;
  * «Развитие» layers and «Сейчас:» lines (`LAYER_SCHEMA`), and self-compression;
  * «Слово и нити» (`THREAD_SCHEMA`): free-form categories (`kind`), `pinned`, exact quotes, and status updates;
  * «Лица» (`FACE_SCHEMA`): mini-cards of side characters;
  * Active Recall (`RECALL_SCHEMA`): choosing chapters/messages, faces, and threads relevant to the next reply.

All prompts enforce an explicit `max_tokens` input budget so proxy/provider turn limits are respected.
"""

from __future__ import annotations

import re
from typing import Any

from tavern.core import tokens as token_count
from tavern.core.prompt import estimate_tokens
from tavern.providers.base import ChatMessage

SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "gist": {"type": "string"}, "summary": {"type": "string"}},
    "required": ["title", "summary"],
    "additionalProperties": False,
}
CHUNK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"notes": {"type": "string"}},
    "required": ["notes"],
    "additionalProperties": False,
}
PLOT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"plot": {"type": "string"}},
    "required": ["plot"],
    "additionalProperties": False,
}

PLOT_MIN_TOKENS, PLOT_MAX_TOKENS = 300, 500
MAX_INPUT_TOKENS = 8000  # default per-request input budget; overridden by connection/plugin settings
MIN_INPUT_TOKENS = 1200
EMERGENCY_MIN_TOKENS = 350
MIN_SUMMARY_CHARS = 40
_LETTER = re.compile(r"[^\W\d_]", re.UNICODE)
_CYRILLIC = re.compile(r"[Ѐ-ӿ]")

RULES = """Rules:
- Write in the language most of the text below is written in{hint}.
- Past tense, plain narration in the third person. Name the characters by name.
- No meta talk: never mention "the chapter", "the summary", "the user", "the AI", "the roleplay", the model or \
out-of-character remarks, and give no advice or evaluation.
- Keep what matters later: who did what and to whom, names, places, numbers, objects, injuries, promises, secrets, \
debts, agreements, and who knows what. Leave out filler and repeated descriptions.
- Do not invent anything that is not in the text. No markdown, no headings, no lists: running prose."""


def cyrillic_share(text: str) -> float:
    """The share of Cyrillic among the letters of `text` (0 for a text with no letters)."""
    letters = _LETTER.findall(text)
    return len(_CYRILLIC.findall(text)) / len(letters) if letters else 0.0


def language_hint(text: str) -> str:
    """What to add to the language rule: «(here: Russian)» for a mostly Cyrillic text, else nothing."""
    return " (here: Russian)" if cyrillic_share(text) > 0.5 else ""


def problem(summary: str, source: str, target_tokens: int) -> str:
    """Why a model's text is not usable ('' when it is): empty or tiny, far too long, or in the wrong script."""
    summary = summary.strip()
    if len(summary) < MIN_SUMMARY_CHARS:
        return "the text is too short"
    if estimate_tokens(summary) > max(3 * target_tokens, 200):
        return "the text is much longer than asked"
    if cyrillic_share(source) > 0.5 and cyrillic_share(summary) < 0.5:
        return "the text must be in Russian, the language of the source"
    if cyrillic_share(source) < 0.1 and cyrillic_share(summary) > 0.5:
        return "the text must be in the language of the source, not in Russian"
    return ""


def shorten(text: str, tokens: int) -> str:
    """`text` cut to about `tokens` tokens, keeping its start and end."""
    if tokens <= 0:
        return ""
    if estimate_tokens(text) <= tokens:
        return text
    if tokens < 24:
        size = token_count.chars_for(text, tokens)
        return text[:size].rstrip()
    head = token_count.chars_for(text, tokens * 2 // 3)
    tail = token_count.chars_for(text[::-1], tokens - tokens * 2 // 3)
    return text[:head].rstrip() + " [...] " + text[len(text) - tail:].lstrip()


def _fit_lines_budget(max_tokens: int, overhead: int, floor: int = 80) -> int:
    """Remaining token budget for scene lines without exceeding `max_tokens`."""
    avail = int(max_tokens) - int(overhead)
    if avail >= floor:
        return avail
    return max(40, avail)


def chapter_lines(messages: list[dict[str, Any]], max_tokens: int = MAX_INPUT_TOKENS) -> list[str]:
    """«Name: text» for each message, strictly fitting within `max_tokens` (including speaker prefixes)."""
    raw = [(m.get("name") or m["role"], " ".join((m.get("content") or "").split())) for m in messages]
    if not raw:
        return []
    budget = max(80, int(max_tokens))
    formatted = [f"{name}: {text}" for name, text in raw]
    total = sum(estimate_tokens(line) + 1 for line in formatted)
    if total <= budget:
        return formatted
    # Reserve space for speaker prefixes and shorten message bodies proportionally so total stays <= budget
    overhead = sum(estimate_tokens(f"{name}: ") + 1 for name, _ in raw)
    avail = max(len(raw) * 8, budget - overhead)
    body_tokens = [max(1, estimate_tokens(text)) for _, text in raw]
    body_sum = sum(body_tokens)
    out: list[str] = []
    for (name, text), cost in zip(raw, body_tokens):
        share = max(8, int(avail * cost / body_sum))
        out.append(f"{name}: {shorten(text, share)}")
    # Final safety trim if rounding pushed over budget
    if sum(estimate_tokens(line) + 1 for line in out) > budget:
        each = max(6, (budget - overhead) // len(out) - 2)
        out = [f"{name}: {shorten(text, each)}" for name, text in raw]
    return out


def default_gist(summary: str) -> str:
    """Fallback 1-2 sentence gist extracted from a summary when the model left `gist` empty."""
    clean = " ".join((summary or "").split())
    if not clean:
        return ""
    parts = re.split(r"(?<=[.!?…])\s+", clean)
    picked = " ".join(parts[:2]).strip()
    if len(picked) > 220:
        picked = picked[:217].rstrip() + "…"
    return picked


def summary_messages(messages: list[dict[str, Any]], previous: str, target_tokens: int, note: str = "",
                     max_tokens: int = MAX_INPUT_TOKENS) -> tuple[list[ChatMessage], str]:
    """The request for one chapter's summary, and the text it retells (for `problem`)."""
    cap = max(EMERGENCY_MIN_TOKENS, int(max_tokens))
    prev_budget = min(500, max(0, (cap - 500) // 4)) if cap >= 700 else 0
    prev = shorten(previous, prev_budget) if previous and prev_budget > 0 else ""
    context = f"The story just before this scene (for context only, do not retell it):\n{prev}\n\n" if prev else ""
    raw_hint = language_hint(" ".join((m.get("content") or "") for m in messages[:4]))
    system = (f"You write the memory of a long roleplay chat. Retell the scene below as a summary of about "
              f"{target_tokens} tokens that a reader will use later instead of the full text. Also give:\n"
              f"- `title`: a short title of two to six words in the same language.\n"
              f"- `gist`: 1-2 short sentences (at most 35 words) stating the key events and outcome for a chapter index.\n"
              f"{RULES.format(hint=raw_hint)}")
    overhead = estimate_tokens(system) + estimate_tokens(context) + (estimate_tokens(note) + 20 if note else 0) + 220
    scene_budget = _fit_lines_budget(cap, overhead, floor=80)
    lines = chapter_lines(messages, max_tokens=scene_budget)
    source = "\n".join(lines)
    if language_hint(source) != raw_hint:
        system = (f"You write the memory of a long roleplay chat. Retell the scene below as a summary of about "
                  f"{target_tokens} tokens that a reader will use later instead of the full text. Also give:\n"
                  f"- `title`: a short title of two to six words in the same language.\n"
                  f"- `gist`: 1-2 short sentences (at most 35 words) stating the key events and outcome for a chapter index.\n"
                  f"{RULES.format(hint=language_hint(source))}")
    user = f"{context}The scene:\n{source}"
    if note:
        user += f"\n\nYour previous answer was refused: {note}. Answer again."
    return [ChatMessage("system", system), ChatMessage("user", user)], source


def chunk_summary_messages(messages: list[dict[str, Any]], chunk_idx: int, total_chunks: int,
                           max_tokens: int = MAX_INPUT_TOKENS, note: str = "") -> tuple[list[ChatMessage], str]:
    """Map step for a chapter too long for one request: compress a slice of messages into factual notes."""
    cap = max(EMERGENCY_MIN_TOKENS, int(max_tokens))
    raw_hint = language_hint(" ".join((m.get("content") or "") for m in messages[:4]))
    system = (f"You are compressing part {chunk_idx} of {total_chunks} of a long roleplay scene so it can be merged into "
              f"a chapter summary later. Write dense factual prose (past tense, third person, same language"
              f"{raw_hint}, 150-350 tokens) keeping all names, actions, places, objects, injuries, "
              f"promises, secrets and outcomes. No meta talk, no lists.")
    overhead = estimate_tokens(system) + (estimate_tokens(note) + 20 if note else 0) + 220
    scene_budget = _fit_lines_budget(cap, overhead, floor=80)
    lines = chapter_lines(messages, max_tokens=scene_budget)
    source = "\n".join(lines)
    user = f"Scene part {chunk_idx}/{total_chunks}:\n{source}"
    if note:
        user += f"\n\nYour previous answer was refused: {note}. Answer again."
    return [ChatMessage("system", system), ChatMessage("user", user)], source


def merge_chunk_summaries_messages(parts: list[str], previous: str, target_tokens: int, note: str = "",
                                   max_tokens: int = MAX_INPUT_TOKENS) -> tuple[list[ChatMessage], str]:
    """Reduce step: combine chunk notes into final {title, gist, summary}."""
    cap = max(EMERGENCY_MIN_TOKENS, int(max_tokens))
    prev_budget = min(450, max(0, (cap - 500) // 4)) if cap >= 700 else 0
    prev = shorten(previous, prev_budget) if previous and prev_budget > 0 else ""
    context = f"The story just before this scene (for context only, do not retell it):\n{prev}\n\n" if prev else ""
    joined = "\n\n".join(f"Part {i}:\n{p}" for i, p in enumerate(parts, 1))
    system = (f"You write the memory of a long roleplay chat. Merge the sequential scene notes below into one cohesive "
              f"chapter summary of about {target_tokens} tokens, plus:\n"
              f"- `title`: a short title of two to six words in the same language.\n"
              f"- `gist`: 1-2 short sentences (at most 35 words) stating the key events and outcome for a chapter index.\n"
              f"{RULES.format(hint=language_hint(joined))}")
    overhead = estimate_tokens(system) + estimate_tokens(context) + (estimate_tokens(note) + 20 if note else 0) + 220
    avail = _fit_lines_budget(cap, overhead, floor=80)
    source = shorten(joined, avail)
    user = f"{context}Scene notes in order:\n{source}"
    if note:
        user += f"\n\nYour previous answer was refused: {note}. Answer again."
    return [ChatMessage("system", system), ChatMessage("user", user)], source


def plot_messages(old: str, summaries: list[tuple[str, str]], note: str = "",
                  max_tokens: int = MAX_INPUT_TOKENS) -> tuple[list[ChatMessage], str]:
    """The request for «Сюжет до сих пор»: the old plot and chapter summaries in story order."""
    cap = max(EMERGENCY_MIN_TOKENS, int(max_tokens))
    old_budget = min(700, max(0, (cap - 450) // 4)) if cap >= 650 else 0
    old_text = shorten(old, old_budget) if old and old_budget > 0 else ""
    raw_source = "\n\n".join(f"{head}\n{text}" for head, text in summaries)
    system = (f"You keep the running plot of a long roleplay chat. Write \"the story so far\" of {PLOT_MIN_TOKENS} to "
              f"{PLOT_MAX_TOKENS} tokens: the main line of events in story order, who the main characters are and "
              f"where things stand now (relationships, open goals and promises). Compress older parts more than "
              f"newer ones.\n{RULES.format(hint=language_hint(raw_source or old_text))}")
    overhead = estimate_tokens(system) + estimate_tokens(old_text) + (estimate_tokens(note) + 20 if note else 0) + 220
    avail = _fit_lines_budget(cap, overhead, floor=80)
    source = shorten(raw_source, avail)
    parts = []
    if old_text:
        parts.append(f"The story so far, as it was written before:\n{old_text}")
    parts.append("New chapters to work in, in story order:\n" + source)
    user = "\n\n".join(parts)
    if note:
        user += f"\n\nYour previous answer was refused: {note}. Answer again."
    return [ChatMessage("system", system), ChatMessage("user", user)], source + old_text


# -- «Развитие персонажа» and «Сейчас:» lines -------------------------------------------------

LAYER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "layers": {"type": "array", "items": {
            "type": "object", "properties": {"who": {"type": "string"}, "text": {"type": "string"}},
            "required": ["who", "text"]}},
        "now_lines": {"type": "array", "items": {
            "type": "object", "properties": {"entry": {"type": "string"}, "line": {"type": "string"}},
            "required": ["entry", "line"]}},
    },
    "required": ["layers", "now_lines"],
}
COMPRESS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
    "additionalProperties": False,
}
LAYER_RULES = """Rules:
- Write in the language most of the scene is written in{hint}.
- Present tense: how things stand NOW. Name the characters by name. No meta talk (never "the chapter", "the layer", \
"the user", "the AI", "the roleplay"), no advice, no markdown, no lists: short running prose.
- Do not invent anything that is not in the scene or in the old text."""
NOW_LINE_MAX_CHARS = 300


def layer_messages(scene: str, people: list[dict[str, str]], entries: list[dict[str, str]], target_tokens: int,
                   note: str = "", max_tokens: int = MAX_INPUT_TOKENS) -> tuple[list[ChatMessage], str]:
    """The request of the development step for one closed chapter, strictly bounded within `max_tokens`."""
    budget = max(EMERGENCY_MIN_TOKENS, int(max_tokens))
    hint = language_hint(scene)
    parts = ["You keep the memory of a long roleplay chat. Maintain concise, strictly factual character-state profiles."]
    if people:
        parts.append(
            f"For each character listed, decide if this scene caused a REAL, LASTING change for them. "
            f"ONLY include characters who actually changed in `layers` — OMIT unchanged characters completely "
            f"(an empty list `[]` is completely fine!).\n"
            f"For each changed character, update their profile of how this character is NOW (at most {target_tokens} tokens, present tense; where it differs from the card, the layer is the truth now) by "
            f"merging their Old layer with the NEW durable facts from this scene:\n"
            f"- State now: location, wounds, physical/magical changes, new status, important items.\n"
            f"- Relationships: concrete shifts toward specific characters and why.\n"
            f"- Active goals, secrets, or deals that changed.\n"
            f"STRICTLY FORBIDDEN:\n"
            f"- Do NOT retell the scene plot beat by beat.\n"
            f"- Do NOT repeat static traits already in the character card.\n"
            f"- Do NOT write filler like 'без изменений', 'не изменился', 'продолжает путь', 'участвовал в сцене'.\n"
            f"- Do NOT invent changes for a character who did not act or experience a lasting shift.")
    if entries:
        parts.append(
            "For each world entry listed that this scene really changed (a place destroyed or taken, an object lost "
            "or found, a status or a ruler changed), write one short sentence about how it is NOW. Omit unchanged "
            "entries (`[]` is fine).")
    parts.append(LAYER_RULES.format(hint=hint))
    parts.append('Answer strictly as JSON: {"layers": [{"who": "<code>", "text": "..."}], '
                 '"now_lines": [{"entry": "<code>", "line": "..."}]}.')
    system = "\n".join(parts)
    sys_tokens = estimate_tokens(system) + (estimate_tokens(note) + 20 if note else 0) + 120
    usable = max(120, budget - sys_tokens)
    scene_budget = max(60, int(usable * 0.45))
    scene_text = shorten(scene, scene_budget)
    rest_budget = max(60, usable - estimate_tokens(scene_text) - 20)
    per_item = max(40, rest_budget // max(1, len(people) + len(entries)))
    old_cap = min(max(target_tokens + 100, 600), max(30, int(per_item * 0.72)))
    card_cap = min(180, max(20, int(per_item * 0.28)))
    user: list[str] = []
    if people:
        user.append("Characters:\n" + "\n\n".join(
            f"{p['code']}: {p['name']}\nCard: {shorten(p['card'], card_cap) or '(none)'}\n"
            f"Old layer: {shorten(p['old'], old_cap) or '(none yet)'}"
            for p in people))
    if entries:
        user.append("World entries:\n" + "\n\n".join(
            f"{e['code']}: {e['title']}\nText: {shorten(e['text'], min(160, card_cap))}\n"
            f"Old line: {shorten(e['old'], 120) or '(none)'}"
            for e in entries))
    user.append(f"The scene that just ended:\n{scene_text}")
    text = "\n\n".join(user)
    if note:
        text += f"\n\nYour previous answer was refused: {note}. Answer again."
    return [ChatMessage("system", system), ChatMessage("user", text)], scene_text


def compress_messages(name: str, text: str, target_tokens: int) -> list[ChatMessage]:
    """The self-compression request: a layer that came out too long, shortened to `target_tokens`."""
    system = (f"Shorten the text below (how the character {name} is now in a long roleplay) to at most {target_tokens} "
              f"tokens. Keep relationships, what happened to them and their present state; drop repetition and older "
              f'details first. Same language, present tense, no meta talk, running prose. Answer as JSON: {{"text": "..."}}.')
    return [ChatMessage("system", system), ChatMessage("user", text)]


def wrong_language(text: str, source: str) -> str:
    """Why a layer or a line is in the wrong script ('' when it is fine)."""
    if not text.strip():
        return ""
    if cyrillic_share(source) > 0.5 and cyrillic_share(text) < 0.5:
        return "the text must be in Russian, the language of the scene"
    if cyrillic_share(source) < 0.1 and cyrillic_share(text) > 0.5:
        return "the text must be in the language of the scene, not in Russian"
    return ""


def cut_to(text: str, tokens: int) -> str:
    """`text` cut at a sentence end to about `tokens` tokens (the last resort of the self-compression)."""
    if estimate_tokens(text) <= tokens:
        return text
    size = token_count.chars_for(text, tokens - 1)  # room for the «…»
    head = text[:size]
    end = max(head.rfind(". "), head.rfind("! "), head.rfind("? "))
    return (head[:end + 1] if end > size // 2 else head.rstrip() + "…").strip()


# -- «Слово и нити» (free-form categories + pinned + status lifecycle) -------------------------------

THREAD_KINDS = ("promise", "vow", "claim", "debt", "secret", "quest")  # legacy keys only, free-form kinds accepted
_NUMBER = {"type": ["integer", "string"]}
THREAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "new": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "kind": {"type": "string"},
                "pinned": {"type": "boolean"},
                "who": {"type": "string"},
                "to": {"type": "string"},
                "quote": {"type": "string"},
                "message_no": _NUMBER,
                "importance": _NUMBER,
                "knows": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["kind", "who", "quote", "message_no"],
        }},
        "changes": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "status": {"type": "string"},
                "message_no": _NUMBER,
                "note": {"type": "string"},
                "told": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["id", "status"],
        }},
    },
    "required": ["new", "changes"],
}


def thread_lines(messages: list[dict[str, Any]], user_name: str = "",
                 max_tokens: int = MAX_INPUT_TOKENS) -> list[str]:
    """«№N Name: text» for each message, strictly fitting within `max_tokens`."""
    raw = [(int(m["depth"]) + 1, m.get("name") or (user_name if m["role"] == "user" and user_name else m["role"]),
            " ".join((m.get("content") or "").split())) for m in messages]
    if not raw:
        return []
    budget = max(80, int(max_tokens))
    formatted = [f"№{n} {name}: {text}" for n, name, text in raw]
    if sum(estimate_tokens(line) + 1 for line in formatted) <= budget:
        return formatted
    overhead = sum(estimate_tokens(f"№{n} {name}: ") + 1 for n, name, _ in raw)
    avail = max(len(raw) * 8, budget - overhead)
    costs = [max(1, estimate_tokens(text)) for _, _, text in raw]
    total = sum(costs)
    out = [f"№{n} {name}: {shorten(text, max(8, int(avail * c / total)))}" for (n, name, text), c in zip(raw, costs)]
    if sum(estimate_tokens(line) + 1 for line in out) > budget:
        each = max(6, (budget - overhead) // len(out) - 2)
        out = [f"№{n} {name}: {shorten(text, each)}" for n, name, text in raw]
    return out


def thread_messages(lines: list[str], people: list[dict[str, str]], open_threads: list[dict[str, str]], *,
                    quests: bool = True, max_tokens: int = MAX_INPUT_TOKENS) -> list[ChatMessage]:
    """The request of the threads step for one closed chapter (or status review), strictly bounded within `max_tokens`."""
    cap = max(EMERGENCY_MIN_TOKENS, int(max_tokens))
    hint = language_hint("\n".join(lines))
    if cap <= 900:
        system = (
            f"Extract commitments/vows/promises/deals/debts/secrets/tasks from the scene{hint} and update Open records "
            f"(kept/broken/dropped). `quote` must be exact words from `message_no`. Empty lists are fine.\n"
            f'JSON: {{"new":[{{"kind":"...","pinned":false,"who":"C1","to":"C2","quote":"...","message_no":1,"importance":2,"knows":[]}}],'
            f'"changes":[{{"id":"T1","status":"kept","message_no":2,"note":"..."}}]}}.'
        )
    else:
        system = "\n".join([
            "You keep the memory of a long roleplay chat: commitments, vows, promises, deals, debts, secrets, threats, "
            "tasks, prophecies, or key facts/claims characters gave their word on. Read the scene (each message has its "
            "number) and answer two things.",
            f"1. New records: important commitments or turning-point statements in this scene. Use a short free-form "
            f"`kind` in the language of the scene{hint} (1-3 words, e.g. обещание, клятва, сделка, долг, тайна, угроза, "
            f"задание, уговор, запрет — pick whatever fits naturally, do NOT force everything into fixed labels)."
            + (" Include tasks/quests when taken." if quests else " Skip trivial quests."),
            "For each record: `kind` (short label); `pinned` (true ONLY for enduring vows/principles/rules the character "
            "must always keep in mind, else false); `who` (code from People); `to` (code, or \"\" for everyone/world); "
            "`quote` (EXACT words copied character for character from that message, 1-2 sentences, never paraphrased); "
            "`message_no` (message number); `importance` (1 minor, 2 matters, 3 key); `knows` (for secrets, codes of "
            "everyone who knows it now, teller included).",
            "2. Status updates of the Open records listed (T1, T2...): check EVERY open record carefully against the scene! "
            "If an obligation, promise, deal, debt, or task was fulfilled -> `kept`; violated/betrayed -> `broken`; "
            "cancelled, released, forgiven, expired or made moot -> `dropped`; if a secret was told to someone new -> "
            "`told` with their codes and `status` `active`. Include `message_no` and a few words `note` why.",
            "Only what the scene really says. Small talk and idle chatter are not records. Do not repeat an open record "
            "as new. Empty lists are fine. No meta talk.",
            'Answer as JSON: {"new": [{"kind": "...", "pinned": false, "who": "C1", "to": "C2", "quote": "...", '
            '"message_no": 12, "importance": 2, "knows": []}], '
            '"changes": [{"id": "T1", "status": "kept", "message_no": 15, "note": "..."}]}.',
        ])
    people_block = "People:\n" + "\n".join(f"{p['code']}: {p['name']}" for p in people)
    base_overhead = estimate_tokens(system) + estimate_tokens(people_block) + 220
    usable = max(120, cap - base_overhead)
    open_block = ""
    if open_threads:
        open_cap = int(usable * (0.25 if usable < 260 else 0.35))
        quote_cap = min(60, max(16, open_cap // max(1, min(len(open_threads), 12))))
        kept_open: list[str] = []
        used_open = 6
        for t in open_threads:
            entry = (f"{t['code']}: {t['kind']} of {t['who']}{' to ' + t['to'] if t['to'] else ''} ({t['status']}): "
                     f"«{shorten(t['quote'], quote_cap)}»")
            cost = estimate_tokens(entry) + 1
            if kept_open and used_open + cost > open_cap:
                break
            if not kept_open and cost > open_cap and open_cap < 40:
                break
            kept_open.append(entry)
            used_open += cost
        if kept_open:
            open_block = "Open records:\n" + "\n".join(kept_open)
    scene_budget = max(80, usable - estimate_tokens(open_block) - 20)
    scene_text = shorten("\n".join(lines), scene_budget)
    user = [people_block]
    if open_block:
        user.append(open_block)
    user.append("The scene:\n" + scene_text)
    return [ChatMessage("system", system), ChatMessage("user", "\n\n".join(user))]


# -- «Лица», mini-cards of side characters ---------------------------------------------------------

FACE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "faces": {"type": "array", "items": {
            "type": "object",
            "properties": {"face": {"type": "string"}, "name": {"type": "string"},
                           "aliases": {"type": "array", "items": {"type": "string"}}, "card": {"type": "string"}},
            "required": ["name", "card"]}},
    },
    "required": ["faces"],
}


def face_messages(lines: list[str], main: list[str], known: list[dict[str, Any]], target_tokens: int,
                  note: str = "", max_tokens: int = MAX_INPUT_TOKENS) -> tuple[list[ChatMessage], str]:
    """The request of the faces step for one closed chapter, bounded within `max_tokens`."""
    raw_scene = "\n".join(lines)
    hint = language_hint(raw_scene)
    system = "\n".join([
        "You keep the memory of a long roleplay chat: its side characters, people without their own character card "
        "(an innkeeper, a guard, a merchant, a neighbour). Read the scene and write a short card for each side "
        "character who really takes part in it (speaks, acts or is dealt with more than once), not for someone "
        "named only in passing.",
        "Never a card for the main characters listed. A side character already known (code F1, F2...) gets "
        "`face` = its code and an updated card: keep what still holds and add what the scene shows; leave a known "
        "one out when the scene adds nothing, and never change one marked locked. A new one gets `face` = \"\".",
        f"`name`: the name as the scene uses it; an unnamed one by the short role word the scene uses (трактирщик, "
        f"guard). `aliases`: other ways the scene refers to the same person. `card`: who they are, how they look and "
        f"speak, what they do, how they stand to the main characters; at most {target_tokens} tokens, running prose, "
        f"no lists.",
        f"Write in the language most of the scene is written in{hint}. Present tense. Only what the scene and the old "
        f"card say, nothing invented. No meta talk (never \"the scene\", \"the user\", \"the AI\", \"the roleplay\").",
        'Answer as JSON: {"faces": [{"face": "F1", "name": "...", "aliases": ["..."], "card": "..."}]}. '
        "An empty list is fine.",
    ])
    known_block = ""
    main_line = f"Main characters: {', '.join(main) if main else '(none)'}"
    cap = max(EMERGENCY_MIN_TOKENS, int(max_tokens))
    base_overhead = estimate_tokens(system) + estimate_tokens(main_line) + (estimate_tokens(note) + 20 if note else 0) + 220
    usable = max(120, cap - base_overhead)
    if known:
        known_cap = int(usable * 0.35)
        card_cap = min(120, max(20, known_cap // max(1, min(len(known), 8))))
        kept_known: list[str] = []
        used_known = 6
        for f in known:
            entry = (
                f"{f['code']}: {f['name']}{' (also: ' + ', '.join(f['aliases']) + ')' if f['aliases'] else ''}"
                f"{' [locked]' if f['locked'] else ''}\nCard: {shorten(f['card'], card_cap) or '(empty)'}"
            )
            cost = estimate_tokens(entry) + 2
            if kept_known and used_known + cost > known_cap:
                break
            kept_known.append(entry)
            used_known += cost
        if kept_known:
            known_block = "Known side characters:\n" + "\n\n".join(kept_known)
    scene_budget = max(80, usable - estimate_tokens(known_block) - 20)
    scene = shorten(raw_scene, scene_budget)
    user = [main_line]
    if known_block:
        user.append(known_block)
    user.append("The scene:\n" + scene)
    text = "\n\n".join(user)
    if note:
        text += f"\n\nYour previous answer was refused: {note}. Answer again."
    return [ChatMessage("system", system), ChatMessage("user", text)], scene


# -- Active Recall (3-level autonomous drill-down: Глава -> Чанки -> Сообщения) --------------------

RECALL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "done": {"type": "boolean"},
        "brief": {"type": "string"},
        "calls": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "tool": {"type": "string"},
                "query": {"type": "string"},
                "chapter": {"type": "string"},
                "chunks": {"type": "array", "items": _NUMBER},
                "from_no": _NUMBER,
                "to_no": _NUMBER,
            },
            "required": ["tool"],
        }},
        "chapters": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "mode": {"type": "string"},
                "chunks": {"type": "array", "items": _NUMBER},
                "from_no": _NUMBER,
                "to_no": _NUMBER,
            },
            "required": ["id"],
        }},
        "faces": {"type": "array", "items": {"type": "string"}},
        "threads": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}


def recall_messages(recent: list[str], chapter_index: list[str], face_list: list[str],
                    thread_list: list[str], *, speaker: str = "", local_hints: list[str] | None = None,
                    max_tokens: int = MAX_INPUT_TOKENS) -> list[ChatMessage]:
    """Prompt for the autonomous 3-level memory navigator (search_memory / read_chapter / read_chunks / read_messages)."""
    system = "\n".join([
        "You are the autonomous memory navigator for a roleplay chat. YOU decide what past information is needed "
        "for the next reply and HOW DEEPLY to inspect it (3 levels: Chapter summary -> Chapter chunks -> Verbatim messages).",
        "Available tools (put in `calls` with `done: false` to inspect before deciding):",
        "1. `search_memory`: {\"tool\": \"search_memory\", \"query\": \"...\"} — instant local search across allowed chapters, chunks, and messages.",
        "2. `read_chapter`: {\"tool\": \"read_chapter\", \"chapter\": \"C1\"} — reads the chapter's merged summary AND lists its saved chunks (#1, #2...) with their message number ranges.",
        "3. `read_chunks`: {\"tool\": \"read_chunks\", \"chapter\": \"C1\", \"chunks\": [1, 2]} — reads the full text of those chunks AND gives exact message links (№from–№to) for each chunk.",
        "4. `read_messages`: {\"tool\": \"read_messages\", \"from_no\": 7, \"to_no\": 12} — reads the EXACT verbatim dialogue messages from that range.",
        "Workflow:",
        "- If nothing from the past is needed, finish immediately: {\"done\": true, \"chapters\": [], \"faces\": [], \"threads\": []}.",
        "- Prefer returning a tight factual `brief` (2-6 bullet facts with №N citations in the chat's language) when facts are enough without dumping raw text.",
        "- Use `chapters` with `mode: \"chunks\"` or `mode: \"messages\"` when exact wording, quotes, passwords, or dialogue details matter.",
        "Pick at most 3 chapters, 4 faces (F1...), and 6 threads (T1...). Answer strictly as JSON.",
    ])
    cap = max(EMERGENCY_MIN_TOKENS, int(max_tokens))
    parts: list[str] = []
    if speaker:
        parts.append(f"Responding character: {speaker}")
    parts.append("Latest messages:\n" + "\n".join(recent))
    if local_hints:
        parts.append("Top local pre-search candidates:\n" + "\n".join(local_hints))
    if chapter_index:
        parts.append("Chapters index:\n" + "\n".join(chapter_index))
    if face_list:
        parts.append("Side characters (faces):\n" + "\n".join(face_list))
    if thread_list:
        parts.append("Active commitments / threads:\n" + "\n".join(thread_list))
    user_text = shorten("\n\n".join(parts), max(240, cap - estimate_tokens(system) - 220))
    return [ChatMessage("system", system), ChatMessage("user", user_text)]
