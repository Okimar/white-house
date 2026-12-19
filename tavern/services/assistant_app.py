"""Everything the page can do, for the assistant (stage 8б-2).

The owner's wish: the assistant can do whatever a person can press on the page. Instead of a tool per
button, `app_call` makes the same HTTP requests the page makes, in process, with:
- a catalog (`app_routes`): every route with its docstring or a hint below;
- closed routes: API keys, installing / enabling plugins, approving theme scripts, the assistant
  itself, updating the app, live streams; theme files and pictures go through their own tools (files, not rows);
- "Отменить" for any change: while the request runs, storage/changelog.Recorder writes down every
  row it changes. Changes wait until no reply is being written anywhere (the recorder sees the
  whole connection) — up to QUIET_WAIT seconds;
- deleting asks the user first (DELETE, and the routes that delete by numbers).

Also here: `read_chat` (the open chat by numbers, as many messages as the settings say, with
reasoning and flags), themes (a new theme from the current one, switched on at once; edit files of
the user's own themes), and `show` (open a chat or a character on the page).
"""

from __future__ import annotations

import asyncio
import base64
import re
from typing import Any

import httpx

from tavern.errors import NotFound
from tavern.services import assistant_screenshots, assistant_tools, assistant_ui
from tavern.services.assistant_tools import Env, Outcome, Tool, ToolError
from tavern.storage import snapshot
from tavern.storage.changelog import Recorder

QUIET_WAIT = 180.0  # seconds a change waits for replies being written elsewhere
MAX_THEME_TEXT = 200_000
THEME_TEXT_FILES = (".css", ".js", ".json", ".svg", ".txt", ".md")
SECRET_WORDS = re.compile(r"^(api_?key|key|keys|secret|token|password|proxy|proxies|access_token)$", re.I)

ALWAYS_CLOSED = re.compile(r"^/(assistant|events|runs/|plugins/asks|updates)")
CLOSED_WRITES = (
    (re.compile(r"^/connections/[^/]+/keys"), "API keys are closed to the assistant"),
    (re.compile(r"^/backups/gdrive"), "the Google Drive sign-in and app pass are closed to the assistant"),
    (re.compile(r"^/backups/[^/]+/restore$"),
     "restoring a copy replaces all the data: closed to the assistant, the user does it on the «Копии» tab"),
    (re.compile(r"^/plugins(?!/command$|/[^/]+/actions/)"), "installing and switching plugins is closed to the assistant"),
    (re.compile(r"^/themes"), "use the theme tools (make_theme, write_theme_file, set_theme)"),
    (re.compile(r"^/assets"), "pictures are files: the assistant cannot add or delete them"),
    (re.compile(r"^/regex/approve"),
     "allowing the rules that came with a card or preset is the user's own decision (they change what the model gets)"),
    (re.compile(r"^/regex/clear"), "удалить все общие правила может только человек"),
    (re.compile(r"^/skills"), "the assistant reads skills (read_skill) but never changes its own instructions"),
    (re.compile(r"^/stt/"), "speech-to-text API key settings are closed to the assistant"),
)
ASK_FIRST = re.compile(r"/(delete-by-numbers)$")
PLUGIN_ACTION = re.compile(r"^/plugins/([^/]+)/actions/([^/]+)$")
# POST routes that only look (they change no rows): they do not wait for replies being written.
READ_POSTS = ("/regex/try", "/regex/display")

# Routes without a docstring of their own: what they take. Everything else: read with GET first
# and send the same field names.
HINTS = {
    "GET /characters": "all characters (id, name)",
    "PUT /characters/{id}": "the whole card data (name, description, personality, scenario, first_mes, "
                            "mes_example, ...); update_character is simpler",
    "DELETE /characters/{id}": "delete a character with its bubbles",
    "GET /chats": "?character_id=&limit= — chats, newest first",
    "POST /chats": "{character_id?} — a new chat (its greeting included)",
    "GET /chats/{id}": "the chat: title, meta (connection_id, preset_id, generator, model, chat_view), members, speakers",
    "PUT /chats/{id}": "{title} — rename",
    "DELETE /chats/{id}": "delete the chat",
    "PUT /chats/{id}/meta": "{connection_id?, model?, preset_id?, generator?, chat_view?: 'bubbles'|'document'|''}",
    "PUT /chats/{id}/speakers": "{order?, others?, max_turns?} — who speaks in multi-character chats",
    "GET /chats/{id}/messages": "?limit=&before_depth= — prefer read_chat",
    "POST /chats/{id}/messages": "{role: 'user'|'assistant'|'system', content, name?} — save a message without generating",
    "POST /chats/{id}/send": "{text, reply_role?, images?, speaker?} — send a user message and start model reply",
    "POST /chats/{id}/continue": "{role?: 'assistant'|'system'|'user', speaker?: char_id} — ask model/character/narrator to write next",
    "POST /chats/{id}/continue-message": "«Дописать»: continue the last assistant message",
    "POST /chats/{id}/talk": "{count?} — «Пусть поговорят»",
    "PUT /chats/{id}/roles": "{role: 'user'|'assistant'|'system', ids?: [...], numbers?: '1-5, 8', all?: bool}",
    "GET /chats/{id}/history": "the chat's message tree (branches)",
    "GET /chats/{id}/search": "?q= — messages containing the words",
    "POST /chats/{id}/branch": "{leaf_id, exact?} — switch to the branch through that message; exact: stop at it, "
                               "so the next message starts a new branch there (the old one stays)",
    "GET /messages/{id}/branches": "the other continuations after this message",
    "PUT /messages/{id}": "{content?, exclude_from_prompt?: bool} — edit message text or hide/unhide it from the model",
    "PUT /messages/{id}/swipe": "{index} — show another version of the message",
    "GET /messages/{id}/swipes": "all swipe versions of a message",
    "DELETE /messages/{id}/swipes/{index}": "delete one swipe version of a message",
    "DELETE /messages/{id}": "delete only this message (all its versions); the later ones stay and move up",
    "GET /messages/{id}/prompt": "what the model saw before writing this message (the 👁 window): every "
                                 "part of the prompt with where it came from (card, bubbles, lorebook, notes)",
    "POST /chats/{id}/impersonate": "the model writes the user's next message",
    "POST /chats/{id}/regenerate": "another version of the last reply",
    "POST /chats/{id}/stop": "stop the reply being written",
    "GET /chats/{id}/members": "the chat's characters: depth, importance, is_me, model_may_write, "
                               "talkativeness, muted, blurb",
    "POST /chats/{id}/members": "{character_id, ...the same fields} — add a character to the chat",
    "PUT /chats/{id}/members/{character_id}": "{depth?, importance?, is_me?, model_may_write?, talkativeness?, "
                                              "muted?, blurb?}",
    "DELETE /chats/{id}/members/{character_id}": "take a character out of the chat",
    "POST /chats/{id}/members/{character_id}/replace": "{character_id} — the chosen character takes this member's "
                                                       "place (settings stay, its messages move to the new one); "
                                                       "the key may be an empty place (`empty: true`, no character)",
    "GET /settings": "the app settings",
    "PUT /settings": "{key: value, ...} — user_name, active_connection, active_preset, default_me, text_colors, "
                     "chat_view, chat_density, chat_font_size, thinking_display, message_actions, message_pinned, "
                     "reading_hide_seconds, notes_display, notes_shown, character_themes, regex_live, retrieval, lorebooks, ...",
    "GET /connections": "connections (no keys): name, base_url, model, params",
    "PUT /connections/{id}": "{name?, model?, params?} — keys are not here. params are ALL the model settings (temperature, top_p, max_tokens, reasoning_effort, max_context_tokens ...): they live only here, not in presets; send the whole object",
    "GET /presets": "prompt presets (the built-in one cannot be changed: copy it with POST /presets {name, from})",
    "GET /presets/{id}": "a preset: its blocks (order, enabled, text) and prompt texts (no model settings: those are on the connection)",
    "PUT /presets/{id}": "{name?, data?} — data as GET returns it",
    "DELETE /presets/{id}": "delete a preset",
    "GET /lorebooks/{id}": "a lorebook", "PUT /lorebooks/{id}": "{name?, description?, settings?}",
    "GET /lorebook-uses": "?scope=global|character|chat&target=... — active lorebooks",
    "PUT /lorebook-uses": "{scope, target?, ids: [...]} — set active lorebooks",
    "PUT /chats/{id}/lore-order": "{order: [...]} — lorebook priority order for this chat",
    "PUT /blocks/{id}": "change a bubble / lorebook entry (fields as GET .../blocks returns)",
    "DELETE /blocks/{id}": "delete a bubble with its sub-bubbles",
    "GET /notes": "?scope=global|character|chat&owner_id= — author's notes",
    "GET /chats/{id}/notes": "all notes active in this chat (chat, characters, global)",
    "POST /notes": "{scope: global|character|chat, owner_id?, title, text, enabled?, depth?, role?, interval?, mode?, place?} — an author's note",
    "PUT /notes/{id}": "change an author's note (fields as GET /notes returns)",
    "DELETE /notes/{id}": "delete an author's note",
    "GET /chats/{id}/message-notes": "notes attached to messages in this chat",
    "POST /chats/{id}/message-notes": "{message_id, text, role?, title?, kind?: 'visible'|'hidden'}",
    "PUT /message-notes/{id}": "change a note kept beside a message",
    "DELETE /message-notes/{id}": "delete a note kept beside a message",
    "GET /regex": "all regex rules grouped by global, characters, presets",
    "GET /regex/rules": "?scope=global|character|preset&owner= — list regex rules",
    "POST /regex/rules": "{scope, owner?, name, find, replace, enabled?, places, when, min_depth?, max_depth?, run_on_edit?, macros?, render_html?, trim?}",
    "PUT /regex/rules/{id}": "update fields of a regex rule",
    "DELETE /regex/rules/{id}": "delete a regex rule",
    "POST /regex/rules/{id}/copy": "duplicate a regex rule",
    "PUT /regex/order": "{scope, owner?, ids: [...]} — reorder regex rules",
    "POST /regex/try": "{rule: {...}, text, chat_id?} — test a regex rule without saving",
    "POST /regex/messages/{id}/original": "restore a message's text before stored regex changed it",
    "GET /groups": "?kind=chat|character|lorebook — groups/folders and item assignments",
    "POST /groups": "{kind: 'chat'|'character'|'lorebook', name} — create a group/folder",
    "POST /groups/assign": "{kind, item_ids: [...], group_id: id|null} — move items to a group (null = ungroup)",
    "PUT /groups/{id}": "{name} — rename a group",
    "DELETE /groups/{id}": "delete a group (items stay)",
    "GET /search": "?q=&character_id=&group_id= — search messages across all chats",
    "GET /profiles": "connection profiles", "DELETE /profiles/{id}": "delete a profile",
    "POST /profiles/{id}/apply": "switch to the profile",
    "GET /parallel": "parallel generation settings",
    "PUT /parallel": "{enabled, mode: 'variants'|'first'|'pick', targets: [{connection, model, count}]}",
    "GET /templates": "instruct templates", "GET /lorebooks": "lorebooks",
    "GET /spending/settings": "spending display, currency, limits, custom model prices",
    "PUT /spending/settings": "update spending display, currency, limits, custom prices",
    "GET /spending/report": "spending by model, by day, plugins, the assistant",
    "GET /backups": "list local backups", "POST /backups": "create a manual backup now",
    "PUT /backups/settings": "configure automatic backups",
    "GET /doctor": "check database and data health", "POST /doctor/fix": "fix issues found by doctor",
}


# --- the page's requests, in process --------------------------------------------------------

_clients: dict[int, httpx.AsyncClient] = {}


def _client(env: Env) -> httpx.AsyncClient:
    """An HTTP client straight into this instance's routes (no network, no access middleware)."""
    client = _clients.get(id(env.ctx))
    if client is None:
        from starlette.applications import Starlette
        from starlette.routing import Mount

        from tavern.app import api_routes, handle_app_error, handle_unexpected  # app imports the services
        from tavern.errors import AppError

        app = Starlette(routes=[Mount("/api", routes=api_routes())],
                        exception_handlers={AppError: handle_app_error, Exception: handle_unexpected})
        app.state.ctx = env.ctx
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tavern")
        _clients[id(env.ctx)] = client
    return client


def _routes() -> list[tuple[str, str, str]]:
    from tavern.app import api_routes

    found = []
    for route in api_routes():
        path = getattr(route, "path", "")
        if not path or path == "/{path:path}" or ALWAYS_CLOSED.match(path):
            continue
        for method in sorted(m for m in (route.methods or ()) if m != "HEAD"):
            if method != "GET" and any(rule.match(path) for rule, _ in CLOSED_WRITES):
                continue
            doc = (route.endpoint.__doc__ or "").strip().split("\n")[0]
            found.append((method, path, HINTS.get(f"{method} {path}", doc)))
    return found


def _secret_keys(value: Any) -> list[str]:
    if isinstance(value, dict):
        found = [k for k in value if SECRET_WORDS.match(str(k))]
        return found + [k for v in value.values() for k in _secret_keys(v)]
    if isinstance(value, list):
        return [k for v in value for k in _secret_keys(v)]
    return []


def _check(method: str, path: str, body: Any) -> None:
    if ALWAYS_CLOSED.match(path):
        raise ToolError(f"{path} is closed to the assistant")
    if method == "GET":
        return
    for rule, reason in CLOSED_WRITES:
        if rule.match(path):
            raise ToolError(reason)
    secrets = _secret_keys(body)
    if secrets:
        raise ToolError(f"Keys and passwords are closed to the assistant (fields {secrets})")
    if path == "/settings" and isinstance(body, dict) and "trusted_theme_scripts" in body:
        raise ToolError("Approving theme scripts is the user's own decision")


def busy_with_replies(ctx: Any) -> bool:
    return any(not key.startswith("assistant:") for key in ctx.runs.running())


async def wait_quiet(env: Env) -> None:
    """A change waits until no reply is written anywhere: the recorder would catch those rows too."""
    waited = 0.0
    while busy_with_replies(env.ctx):
        if waited >= QUIET_WAIT:
            raise ToolError("A reply is still being written; try again when it is done")
        await asyncio.sleep(0.2)
        waited += 0.2


def _request_args(args: dict[str, Any]) -> tuple[str, str, dict[str, str], Any]:
    method = str(args.get("method", "GET")).upper()
    if method not in ("GET", "POST", "PUT", "DELETE"):
        raise ToolError("method must be GET, POST, PUT or DELETE")
    path = args.get("path")
    if not isinstance(path, str) or not path.startswith("/"):
        raise ToolError("path must start with / (e.g. /chats/abc/members)")
    path = path.removeprefix("/api").split("?", 1)[0] or "/"
    query = args.get("query") or {}
    if not isinstance(query, dict):
        raise ToolError("query must be an object of names and values")
    return method, path, {str(k): str(v) for k, v in query.items()}, args.get("body")


def _action_info(ctx: Any, method: str, path: str) -> dict[str, Any]:
    """What a plugin declared about the action this request calls (api.action: describe, reads, confirm)."""
    found = PLUGIN_ACTION.match(path) if method == "POST" else None
    if found is None or ctx.plugins is None:
        return {}
    return ctx.plugins.action_info.get((found.group(1), found.group(2)), {})


def _ask_app_call(env: Env, args: dict[str, Any]) -> str:
    method, path, _, _ = _request_args(args)
    if method == "DELETE" or ASK_FIRST.search(path):
        return str(args.get("what") or f"{method} {path}")
    confirm = _action_info(env.ctx, method, path).get("confirm")
    if confirm:  # a plugin's action that must be allowed by the user (e.g. making a mini-card)
        return str(args.get("what") or confirm)
    return ""


async def app_call(env: Env, args: dict[str, Any]) -> Outcome:
    method, path, query, body = _request_args(args)
    _check(method, path, body)
    client = _client(env)
    kwargs: dict[str, Any] = {"params": query}
    if body is not None and method != "GET":
        kwargs["json"] = body
    if method == "GET" or path in READ_POSTS or _action_info(env.ctx, method, path).get("reads"):
        response = await client.request(method, "/api" + path, **kwargs)
        return Outcome({"status": response.status_code, "data": _answer(response)})
    await wait_quiet(env)
    with Recorder(env.ctx.db) as rec:
        response = await client.request(method, "/api" + path, **kwargs)
    result = {"status": response.status_code, "data": _answer(response)}
    if not rec.changed:
        return Outcome(result)
    what = str(args.get("what") or f"{method} {path}")[:200]
    return Outcome(result, what, rec.snapshot(), ("all",))


def _answer(response: httpx.Response) -> Any:
    kind = response.headers.get("content-type", "")
    if "json" in kind:
        return response.json()
    if kind.startswith("text/") and len(response.content) < 200_000:
        return response.text
    return f"[{kind or 'binary'}, {len(response.content)} bytes]"


def _plugin_action_lines(ctx: Any) -> list[str]:
    """The actions of switched-on plugins that describe themselves (api.action(..., describe=)), one line each."""
    if ctx.plugins is None:
        return []
    out = []
    for (plugin_id, name), info in sorted(ctx.plugins.action_info.items()):
        if not info.get("describe"):
            continue
        marks = (" [reads only]" if info.get("reads") else "") + (" [asks the user first]" if info.get("confirm") else "")
        out.append(f"POST /plugins/{plugin_id}/actions/{name} — {info['describe']}{marks}")
    return out


async def app_routes(env: Env, args: dict[str, Any]) -> Outcome:
    words = str(args.get("filter") or "").lower().split()
    lines = [f"{m} {p} — {d}" if d else f"{m} {p}" for m, p, d in _routes()]
    lines += _plugin_action_lines(env.ctx)
    if words:
        lines = [line for line in lines if all(w in line.lower() for w in words)]
    return Outcome("\n".join(lines) or "nothing matches")


# --- reading a chat ---------------------------------------------------------------------------


def _chat_id(env: Env, args: dict[str, Any]) -> str:
    chat_id = args.get("chat_id") or env.chat_id
    if not isinstance(chat_id, str) or not chat_id:
        raise ToolError("No chat is open; give chat_id")
    env.ctx.chats.get_chat(chat_id)
    return chat_id


async def read_chat(env: Env, args: dict[str, Any]) -> Outcome:
    from tavern.services.assistant import get_settings  # it imports this module

    ctx = env.ctx
    chat_id = _chat_id(env, args)
    path = ctx.chats.active_path(chat_id)
    total = len(path)
    first, last = args.get("from_number"), args.get("to_number")
    if first is not None or last is not None:
        try:
            low, high = int(first or 1), int(last or total)
        except (TypeError, ValueError):
            raise ToolError("from_number and to_number are message numbers") from None
        chosen = [m for m in path if low <= m["depth"] + 1 <= high]
    else:
        count = args.get("last")
        count = get_settings(ctx)["read_messages"] if count is None else count
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ToolError("last must be a number (0 = the whole chat)")
        chosen = path[-count:] if count else path
    lines = []
    for m in chosen:
        flags = [f for f, on in (("hidden from the model", m["exclude_from_prompt"]),
                                 ("service message", m["hidden"])) if on]
        meta = m["swipe_meta"]
        head = f"#{m['depth'] + 1} id={m['id']} {m['role']}" + (f" {m['name']}" if m["name"] else "")
        if m["swipe_count"] > 1:
            head += f" (version {m['active_swipe'] + 1} of {m['swipe_count']})"
        if flags:
            head += " [" + ", ".join(flags) + "]"
        if meta.get("via"):
            head += f" [answered via {meta['via']}]"
        lines.append(head + ":\n" + m["content"])
        if meta.get("reasoning"):
            lines.append(f"  (the model's reasoning for #{m['depth'] + 1}: {meta['reasoning']})")
    shown = f"messages {chosen[0]['depth'] + 1}–{chosen[-1]['depth'] + 1} of {total}" if chosen else f"0 of {total}"
    # Keep read_chat within a safe prompt budget (newest messages preserved in full).
    max_chat_chars = 24_000
    body = "\n\n".join(lines)
    if len(body) > max_chat_chars:
        kept: list[str] = []
        size = 0
        for chunk in reversed(lines):
            if kept and size + len(chunk) + 2 > max_chat_chars:
                break
            kept.append(chunk)
            size += len(chunk) + 2
        kept.reverse()
        body = (f"[Older messages omitted to fit context; pass from_number/to_number to read earlier ones.]\n\n"
                + "\n\n".join(kept))
    return Outcome(f"Chat {chat_id}, {shown}:\n\n" + body)


async def replace_in_chat(env: Env, args: dict[str, Any]) -> Outcome:
    """Atomic find/replace (plain or JS regex) across active-branch messages of a chat, with full undo."""
    from tavern.core.regex import build_spec
    from tavern.core.regex_runner import RUNNER

    chat_id = _chat_id(env, args)
    find = args.get("find")
    if not isinstance(find, str) or find == "":
        raise ToolError("Argument 'find' must be non-empty text (or /pattern/flags when regex=true)")
    replace = args.get("replace", "")
    if not isinstance(replace, str):
        raise ToolError("Argument 'replace' must be text")
    use_regex = bool(args.get("regex", False))
    roles = args.get("roles")
    if roles is not None:
        if not isinstance(roles, list) or any(r not in ("user", "assistant", "system") for r in roles):
            raise ToolError("Argument 'roles' must be a list of 'user', 'assistant', 'system'")
        role_set = set(roles)
    else:
        role_set = {"user", "assistant", "system"}
    dry_run = bool(args.get("dry_run", False))
    path = env.ctx.chats.active_path(chat_id)
    total = len(path)
    first, last = args.get("from_number"), args.get("to_number")
    if first is not None or last is not None:
        try:
            low, high = int(first or 1), int(last or total)
        except (TypeError, ValueError):
            raise ToolError("from_number and to_number must be message numbers") from None
        targets = [m for m in path if low <= m["depth"] + 1 <= high and m["role"] in role_set]
    else:
        targets = [m for m in path if m["role"] in role_set]
    if not targets:
        return Outcome({"changed": 0, "checked": 0, "note": "no matching messages"})

    updates: list[tuple[dict[str, Any], str]] = []
    if use_regex:
        spec, _ = build_spec({"find": find, "replace": replace, "macros": "none", "trim": []})
        items = [{"text": m["content"] or "", "rules": [0]} for m in targets]
        outcome = RUNNER.run([spec], items)
        if outcome.skipped:
            raise ToolError(f"Regex skipped ({outcome.skipped.get(0, 'error')})")
        for m, out in zip(targets, outcome.outs):
            if out != (m["content"] or ""):
                updates.append((m, out))
    else:
        for m in targets:
            before = m["content"] or ""
            after = before.replace(find, replace)
            if after != before:
                updates.append((m, after))

    if dry_run or not updates:
        return Outcome({
            "dry_run": dry_run,
            "checked": len(targets),
            "changed": len(updates),
            "sample": [{"number": m["depth"] + 1, "id": m["id"], "role": m["role"],
                        "before": (m["content"] or "")[:120], "after": after[:120]}
                       for m, after in updates[:5]],
        })

    await wait_quiet(env)
    with Recorder(env.ctx.db) as rec:
        for m, after in updates:
            env.ctx.chats.set_content(m["id"], after)
    what = str(args.get("what") or f"Замена текста в чате: изменено сообщений — {len(updates)}")[:200]
    return Outcome(
        {"ok": True, "checked": len(targets), "changed": len(updates)},
        what, rec.snapshot(), ("chat",),
    )


# --- themes -----------------------------------------------------------------------------------


def _active_theme(env: Env) -> str:
    return env.ctx.settings.get("theme") or "default"


async def list_themes(env: Env, args: dict[str, Any]) -> Outcome:
    active = _active_theme(env)
    return Outcome([{"id": t["id"], "name": t["name"], "built_in": t["builtin"], "on": t["id"] == active,
                     "files": [f["path"] for f in env.ctx.themes.files(t["id"])]}
                    for t in env.ctx.themes.list()])


async def read_theme_file(env: Env, args: dict[str, Any]) -> Outcome:
    theme_id = str(args.get("theme_id") or _active_theme(env))
    path = env.ctx.themes.file(theme_id, str(args.get("path") or "theme.css"))
    if path.suffix not in THEME_TEXT_FILES:
        return Outcome(f"[{path.suffix} file, {path.stat().st_size} bytes]")
    return Outcome(path.read_text(encoding="utf-8", errors="replace")[:MAX_THEME_TEXT])


def _settings_snapshot(env: Env, key: str) -> dict[str, Any]:
    snap = snapshot.capture(env.ctx.db, "settings", {"key": key})
    if not snap["rows"]:
        snapshot.created(snap, "settings", {"key": key})
    return snap


async def make_theme(env: Env, args: dict[str, Any]) -> Outcome:
    name = args.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ToolError("A theme needs a name")
    source = str(args.get("from") or _active_theme(env))
    css = args.get("css")
    if css is not None and (not isinstance(css, str) or len(css) > MAX_THEME_TEXT):
        raise ToolError("css must be text (the whole theme.css)")
    undo = _settings_snapshot(env, "theme")
    theme = env.ctx.themes.create(name, source=source)
    undo["themes"] = [{"id": theme["id"], "made": True}]
    if css is not None:
        env.ctx.themes.write_file(theme["id"], "theme.css", css.encode("utf-8"))
    env.ctx.settings.set("theme", theme["id"])
    note = "on now" + ("; its effects script runs only after the user approves it in Темы" if theme.get("script")
                       else "")
    return Outcome({"id": theme["id"], "note": note}, f"Новая тема «{theme['name']}» включена", undo, ("theme",))


async def write_theme_file(env: Env, args: dict[str, Any]) -> Outcome:
    theme_id = str(args.get("theme_id") or _active_theme(env))
    rel = str(args.get("path") or "theme.css")
    content = args.get("content")
    if not isinstance(content, str) or len(content) > MAX_THEME_TEXT:
        raise ToolError("content must be the whole file as text")
    if not rel.endswith(THEME_TEXT_FILES):
        raise ToolError(f"Only text files: {', '.join(THEME_TEXT_FILES)}")
    if env.ctx.themes.get(theme_id)["builtin"]:
        raise ToolError("Built-in themes are not changed: make_theme makes your own copy")
    try:
        old = env.ctx.themes.file(theme_id, rel).read_bytes()
    except NotFound:
        old = None
    theme = env.ctx.themes.write_file(theme_id, rel, content.encode("utf-8"))
    undo = {**snapshot.empty(), "themes": [{"id": theme_id, "path": rel,
                                            "old": base64.b64encode(old).decode("ascii") if old is not None else None}]}
    note = "saved" + ("; a changed effects script runs only after the user approves it in Темы" if rel.endswith(".js")
                      else "")
    return Outcome({"note": note}, f"Тема «{theme['name']}»: изменён {rel}", undo, ("theme",))


async def set_theme(env: Env, args: dict[str, Any]) -> Outcome:
    theme = env.ctx.themes.get(str(args.get("theme_id") or ""))
    undo = _settings_snapshot(env, "theme")
    env.ctx.settings.set("theme", theme["id"])
    return Outcome({"ok": True}, f"Включена тема «{theme['name']}»", undo, ("theme",))


async def set_theme_colors(env: Env, args: dict[str, Any]) -> Outcome:
    theme_id = str(args.get("theme_id") or _active_theme(env))
    colors = args.get("colors")
    if not isinstance(colors, dict):
        raise ToolError("Argument 'colors' must be an object (e.g. {\"bg\": \"#111\", \"accent\": \"#ff85b8\"})")
    if env.ctx.themes.get(theme_id)["builtin"]:
        raise ToolError("Built-in themes are not changed: make_theme first")
    try:
        old = env.ctx.themes.file(theme_id, "theme.css").read_bytes()
    except NotFound:
        old = None
    theme = env.ctx.themes.set_colors(theme_id, colors)
    undo = {**snapshot.empty(), "themes": [{"id": theme_id, "path": "theme.css",
                                            "old": base64.b64encode(old).decode("ascii") if old is not None else None}]}
    return Outcome({"ok": True}, f"Тема «{theme['name']}»: обновлены цвета", undo, ("theme",))


async def delete_theme_file(env: Env, args: dict[str, Any]) -> Outcome:
    theme_id = str(args.get("theme_id") or _active_theme(env))
    rel = str(args.get("path") or "")
    if not rel:
        raise ToolError("Argument 'path' is required")
    if env.ctx.themes.get(theme_id)["builtin"]:
        raise ToolError("Built-in themes cannot be modified")
    old = env.ctx.themes.file(theme_id, rel).read_bytes()
    theme = env.ctx.themes.get(theme_id)
    env.ctx.themes.delete_file(theme_id, rel)
    undo = {**snapshot.empty(), "themes": [{"id": theme_id, "path": rel,
                                            "old": base64.b64encode(old).decode("ascii")}]}
    return Outcome({"ok": True}, f"Тема «{theme['name']}»: удалён файл {rel}", undo, ("theme",))


def _ask_delete_theme(env: Env, args: dict[str, Any]) -> str:
    theme = env.ctx.themes.get(str(args.get("theme_id") or ""))
    return f"Удалить тему «{theme['name']}»?"


async def delete_theme(env: Env, args: dict[str, Any]) -> Outcome:
    theme_id = str(args.get("theme_id") or "")
    theme = env.ctx.themes.get(theme_id)
    if theme["builtin"]:
        raise ToolError("Built-in themes cannot be deleted")
    undo = _settings_snapshot(env, "theme")
    env.ctx.themes.delete(theme_id)
    if env.ctx.settings.get("theme") == theme_id:
        env.ctx.settings.delete("theme")
    return Outcome({"ok": True}, f"Удалена тема «{theme['name']}»", undo, ("theme",))


def undo_themes(ctx: Any, items: list[dict[str, Any]]) -> None:
    """The file side of undoing theme tools (the setting comes back with the rows)."""
    for item in items:
        if item.get("made"):
            try:
                ctx.themes.delete(item["id"])  # kept in the theme's history, restorable in Темы
            except NotFound:
                pass
        elif item.get("old") is None:
            try:
                ctx.themes.delete_file(item["id"], item["path"])
            except NotFound:
                pass
        else:
            ctx.themes.write_file(item["id"], item["path"], base64.b64decode(item["old"]))


# --- the page ---------------------------------------------------------------------------------


async def drive_guide(env: Env, args: dict[str, Any]) -> Outcome:
    from tavern.services.gdrive import guide_text

    return Outcome({"guide": guide_text(), "note": "give this text to the user word for word"})


def _message_loc(ctx: Any, message_id: str, expected_chat_id: str = "") -> dict[str, Any]:
    """Return {chat_id, id, depth, on_path} so the page reveals a message cleanly (loading older pages, preserving branch)."""
    msg = ctx.chats.get_message(message_id)
    cid = msg["chat_id"]
    if expected_chat_id and cid != expected_chat_id:
        raise ToolError(f"Message {message_id!r} belongs to chat {cid!r}, not {expected_chat_id!r}")
    path = {m["id"] for m in ctx.chats.active_path(cid)}
    return {"chat_id": cid, "id": msg["id"], "depth": msg["depth"], "on_path": msg["id"] in path}


def _find_chat(env: Env, *, chat_id: str = "", title: str = "") -> dict[str, Any]:
    if chat_id:
        return env.ctx.chats.get_chat(chat_id)
    needle = title.strip().casefold()
    if not needle:
        raise ToolError("Provide chat_id or title")
    chats = env.ctx.chats.list_chats(limit=500)
    exact = [c for c in chats if (c.get("title") or "").strip().casefold() == needle]
    if len(exact) == 1:
        return exact[0]
    matches = exact or [c for c in chats if needle in (c.get("title") or "").strip().casefold()]
    if not matches:
        sample = ", ".join(f"«{c['title']}» ({c['id']})" for c in chats[:10])
        raise ToolError(f"No chat matching {title!r}. Recent chats: {sample or 'none'}")
    if len(matches) > 1:
        listed = "; ".join(f"«{c['title']}» (id {c['id']})" for c in matches[:10])
        # Pick the most recently updated match only if caller explicitly asks, else report candidates clearly
        return matches[0] if (len(exact) == 0 and matches[0]["title"].casefold().startswith(needle)) else _ambiguous_chat(title, listed)
    return matches[0]


def _ambiguous_chat(title: str, listed: str) -> dict[str, Any]:
    raise ToolError(f"Several chats match {title!r}: {listed}. Pass exact chat_id.")


async def list_chats(env: Env, args: dict[str, Any]) -> Outcome:
    """List chats filtered optionally by title substring or character_id."""
    query = str(args.get("query") or "").strip().casefold()
    char_id = str(args.get("character_id") or "").strip() or None
    limit = max(1, min(200, int(args.get("limit") or 50)))
    rows = env.ctx.chats.list_chats(char_id, limit=500)
    if query:
        rows = [c for c in rows if query in (c.get("title") or "").casefold()]
    return Outcome([
        {"id": c["id"], "title": c["title"], "character_id": c.get("character_id") or "",
         "messages": c.get("message_count", 0), "updated_at": c.get("updated_at", "")}
        for c in rows[:limit]
    ])


async def search_messages(env: Env, args: dict[str, Any]) -> Outcome:
    """Search messages across all chats or inside one chat, returning ids, numbers, snippets, and branch status."""
    from tavern.services import search as search_service

    query = str(args.get("query") or "").strip()
    if len(query) < 2:
        raise ToolError("Argument 'query' must be at least 2 characters")
    chat_id = str(args.get("chat_id") or "").strip()
    limit = max(1, min(50, int(args.get("limit") or 20)))
    if chat_id:
        chat = env.ctx.chats.get_chat(chat_id)
        path = {m["id"] for m in env.ctx.chats.active_path(chat_id)}
        found = env.ctx.chats.search_messages(chat_id, query)[:limit]
        return Outcome([
            {"chat_id": chat_id, "chat_title": chat["title"], "message_id": m["id"],
             "depth": m["depth"], "number": m["depth"] + 1, "role": m["role"],
             "name": m.get("name") or "", "on_path": m["id"] in path,
             "snippet": " ".join((m.get("content") or "").split())[:220]}
            for m in found
        ])
    result = search_service.search(env.ctx, "chats", query, limit=limit)
    return Outcome([
        {"chat_id": h["chat_id"], "chat_title": h.get("chat_title") or "", "message_id": h["id"],
         "depth": h["depth"], "number": h["depth"] + 1, "role": h.get("role") or "",
         "name": h.get("name") or "", "on_path": bool(h.get("on_path")),
         "snippet": h.get("snippet") or ""}
        for h in result.get("hits", [])
    ])


async def open_chat(env: Env, args: dict[str, Any]) -> Outcome:
    """Open a chat by id or title, optionally searching and jumping directly to a message in it."""
    cid = str(args.get("chat_id") or "").strip()
    title = str(args.get("title") or "").strip()
    chat = _find_chat(env, chat_id=cid, title=title)
    payload: dict[str, Any] = {"chat_id": chat["id"]}
    message_id = str(args.get("message_id") or "").strip()
    query = str(args.get("query") or "").strip()
    found_info: dict[str, Any] | None = None
    if message_id:
        loc = _message_loc(env.ctx, message_id, chat["id"])
        payload.update(message_id=loc["id"], depth=loc["depth"], on_path=loc["on_path"])
        found_info = {"message_id": loc["id"], "number": loc["depth"] + 1, "on_path": loc["on_path"]}
    elif query:
        hits = env.ctx.chats.search_messages(chat["id"], query)
        if not hits:
            return Outcome({"ok": False, "chat_id": chat["id"], "chat_title": chat["title"],
                            "note": f"Chat found, but no message matched {query!r}"})
        best = hits[-1]
        loc = _message_loc(env.ctx, best["id"], chat["id"])
        payload.update(message_id=loc["id"], depth=loc["depth"], on_path=loc["on_path"])
        found_info = {"message_id": loc["id"], "number": loc["depth"] + 1, "on_path": loc["on_path"],
                      "matches": len(hits), "snippet": " ".join((best.get("content") or "").split())[:200]}
    try:
        res = await assistant_ui.request(env.ctx, "open_chat", payload)
        return Outcome({"ok": True, "chat_id": chat["id"], "chat_title": chat["title"],
                        "message": found_info, "state": res.get("state")})
    except assistant_ui.NoPage as exc:
        raise ToolError(str(exc)) from None


async def show(env: Env, args: dict[str, Any]) -> Outcome:
    if args.get("chat_id"):
        env.ctx.chats.get_chat(str(args["chat_id"]))
        env.ctx.notices.emit("assistant_show", chat_id=str(args["chat_id"]))
    elif args.get("character_id"):
        env.ctx.characters.get(str(args["character_id"]))
        env.ctx.notices.emit("assistant_show", character_id=str(args["character_id"]))
    else:
        raise ToolError("Give chat_id or character_id")
    return Outcome({"ok": True, "note": "opened on the page"})


async def ui_state(env: Env, args: dict[str, Any]) -> Outcome:
    """Read live structured UI state & visible controls from the open browser page (instant, no screenshots)."""
    try:
        result = await assistant_ui.request(env.ctx, "state")
    except assistant_ui.NoPage as exc:
        raise ToolError(str(exc)) from None
    return Outcome(result)


async def ui_action(env: Env, args: dict[str, Any]) -> Outcome:
    """Execute a direct UI action in the open browser page without screenshots."""
    action = str(args.get("action") or "").strip()
    if not action:
        raise ToolError("Argument 'action' is required")
    payload = dict(args.get("payload") or {})
    if not isinstance(args.get("payload") or {}, dict):
        raise ToolError("Argument 'payload' must be an object")
    if action in ("open_chat", "scroll_to_message") and payload.get("message_id"):
        try:
            loc = _message_loc(env.ctx, str(payload["message_id"]), str(payload.get("chat_id") or ""))
            payload.setdefault("depth", loc["depth"])
            payload.setdefault("on_path", loc["on_path"])
            if action == "open_chat":
                payload.setdefault("chat_id", loc["chat_id"])
        except NotFound:
            pass
    try:
        result = await assistant_ui.request(env.ctx, action, payload)
    except assistant_ui.NoPage as exc:
        raise ToolError(str(exc)) from None
    return Outcome(result)


async def screenshot(env: Env, args: dict[str, Any]) -> Outcome:
    """Ask the open page for a picture of itself; the model sees it with the next results (ADR 0020)."""
    what = str(args.get("what") or "screen").lower()
    try:
        media, data = await assistant_screenshots.request(env.ctx, what)
    except assistant_screenshots.NoPage as exc:
        raise ToolError(str(exc)) from None
    return Outcome({"ok": True, "what": assistant_screenshots.WHAT[what], "bytes": len(data) * 3 // 4,
                    "note": "The picture comes to you as an image with the next message. Look at it and judge by it. "
                            "If you cannot see any picture, say so plainly and tell the user to pick a model that "
                            "reads pictures for the assistant (Помощник → модели); never describe what you did not see."},
                   images=((media, data),))


TOOLS = (
    Tool("list_chats", "List chats (newest first), optionally filtered by title substring or character_id.",
         {"query": "optional title substring", "character_id": "optional character id", "limit": "optional max count"},
         list_chats),
    Tool("search_messages", "Search messages across all chats or inside one chat. Returns chat_id, chat_title, "
         "message_id, number, role, name, on_path, snippet.",
         {"query": "words or \"exact phrase\" (min 2 chars)", "chat_id": "optional: search only in this chat",
          "limit": "optional max results (default 20)"}, search_messages, required=("query",)),
    Tool("open_chat", "Open a specific chat on the page by id or title, and optionally search/jump right to a message "
         "(loads older history automatically and preserves branch).",
         {"chat_id": "optional exact chat id", "title": "optional chat title (substring ok)",
          "message_id": "optional exact message id to jump to", "query": "optional phrase to find and jump to in that chat"},
         open_chat),
    Tool("ui_state", "Read live UI state of the open page as structured JSON (screen, viewport, layout, open chat, "
         "open dialogs/settings tab, visible interactive controls incl. custom Select options). Instant, no screenshots.", {}, ui_state),
    Tool("ui_action", "Control the app UI directly without screenshots: navigate, open any dialog/settings tab, "
         "toggle device UI modes/chat look, or click/fill controls. Actions: go_home | open_chat {chat_id, message_id?, depth?, on_path?} | "
         "create_new_chat {character_id?} | open_settings {tab?: main|connections|spending|prompt|lore|look|regex|pictures|plugins|skills|changes|backups} | "
         "close_dialogs | open_character {character_id?} | open_character_chats {character_id} | open_lorebook {lorebook_id} | "
         "open_members | open_notes | open_search {query?, scope?: chats|assistant} | open_search_in_chat {query} | "
         "open_prompt {message_id?} | open_branches {message_id} | open_sheet {section: chats|characters|lorebooks|null} | "
         "open_new_chat_picker | open_plugin_window {plugin_id} | set_menu_mode {mode: top|side} | set_menu_folded {folded: bool} | "
         "set_reading_mode {enabled: bool} | set_show_hidden_notes {enabled: bool} | set_chat_view {view: bubbles|document|''} | "
         "set_chat_density {density: compact|roomy} | set_chat_font_size {size: 12..28|null} | "
         "set_thinking_display {mode: folded|open|hidden} | set_message_actions {mode: menu|always} | "
         "set_composer_text {text} | scroll_to_message {message_id, depth?, on_path?} | scroll_to_bottom | scroll_to_top | "
         "click {slot?, aria_label?, text?, selector?} | set_input {slot?, aria_label?, text?, selector?, value}.",
         {"action": "action name", "payload": "optional object of parameters"}, ui_action, required=("action",)),
    Tool("screenshot", "Legacy screenshot tool (hidden from default prompt; use ui_state / ui_action instead).",
         {"what": "screen | phone | tablet (default screen)"}, screenshot, hidden=True),
    Tool("app_routes", "Search the HTTP API catalog (METHOD /path — schema). Prefer the built-in map first; use filter to narrow.",
         {"filter": "optional keywords, e.g. 'regex' or 'groups'"}, app_routes),
    Tool("app_call", "Execute any allowed API request (GET/POST/PUT/DELETE). Changes are undoable; DELETE asks first.",
         {"method": "GET | POST | PUT | DELETE", "path": "/settings, /chats/<id>/meta, /regex/rules ...",
          "query": "optional object", "body": "optional JSON",
          "what": "short Russian summary for the journal/undo"},
         app_call, _ask_app_call, ("method", "path")),
    Tool("read_chat", "Read messages of a chat with role, name, flags and reasoning (default: open chat, last N).",
         {"chat_id": "optional", "last": "how many from end (0 = all)",
          "from_number": "optional first #", "to_number": "optional last #"}, read_chat),
    Tool("replace_in_chat", "Bulk find-and-replace (plain text or JS /pattern/flags regex) across messages of a chat in ONE call with full undo.",
         {"chat_id": "optional (default open chat)", "find": "text or /pattern/flags", "replace": "replacement text",
          "regex": "optional bool (default false)", "roles": "optional list of user|assistant|system",
          "from_number": "optional first #", "to_number": "optional last #", "dry_run": "optional bool"},
         replace_in_chat, required=("find",)),
    Tool("list_themes", "List themes: id, name, built_in, on, files.", {}, list_themes),
    Tool("read_theme_file", "Read a theme file as text (default: active theme's theme.css).",
         {"theme_id": "optional", "path": "theme.css | theme.json | script.js ..."}, read_theme_file),
    Tool("make_theme", "Create a new theme from the active one (or `from`) and switch it on.",
         {"name": "theme name", "css": "optional whole theme.css", "from": "optional source theme id"},
         make_theme, required=("name",)),
    Tool("write_theme_file", "Replace a text file of a user theme (for built-in: make_theme first).",
         {"theme_id": "optional", "path": "theme.css | script.js ...", "content": "whole file"},
         write_theme_file, required=("content",)),
    Tool("set_theme_colors", "Set main palette colors of a user theme (bg, panel, fg, accent, ...).",
         {"theme_id": "optional", "colors": "object {bg, panel, fg, accent, ...}"},
         set_theme_colors, required=("colors",)),
    Tool("delete_theme_file", "Delete a file from a user theme.",
         {"theme_id": "optional", "path": "relative file path"}, delete_theme_file, required=("path",)),
    Tool("set_theme", "Switch active theme.", {"theme_id": "theme id"}, set_theme, required=("theme_id",)),
    Tool("delete_theme", "Delete a user theme (asks first).", {"theme_id": "theme id"},
         delete_theme, _ask_delete_theme, required=("theme_id",)),
    Tool("drive_guide", "Google Drive backup setup guide (give text verbatim).", {}, drive_guide),
    Tool("show", "Open a chat or character card on the page (shortcut for ui_action).",
         {"chat_id": "or", "character_id": "one of the two"}, show),
)

assistant_tools.TOOLS.update({t.name: t for t in TOOLS})  # the step loop sees one list
