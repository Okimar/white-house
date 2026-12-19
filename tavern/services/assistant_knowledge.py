"""Compact, verified map of White House (Tavern) UI screens, settings keys, and API routes.

Given directly to the assistant so it knows the whole app by heart without burning 3-5
`app_routes` round-trips or inventing workarounds for built-in features (e.g. `text_colors`).
"""

from __future__ import annotations

APP_MAP = """WHITE HOUSE (TAVERN) — COMPLETE INTERFACE & API MAP (know this by heart; never guess):

1. SCREENS & TOP BAR (control directly with `ui_action`, inspect with `ui_state` — NEVER take screenshots):
- Home («Недавние»): recent chats list + «+ Новый чат». Action: `ui_action(action="go_home")`.
- Finding & opening chats / messages (ALWAYS use these first when asked to open a chat or find a message!):
  * `list_chats(query?, character_id?, limit?)` — list/filter chats by title or character.
  * `search_messages(query, chat_id?, limit?)` — search across ALL chats or inside one chat.
  * `open_chat(chat_id?, title?, message_id?, query?)` — opens the chat on screen and jumps directly to the matching message (loads older history automatically).
  * `ui_action("create_new_chat", {character_id?})`, `ui_action("open_character_chats", {character_id})`, `ui_action("open_search_in_chat", {query})`, `ui_action("open_search", {query?, scope?})`.
- Menu bar (2 device modes in Настройки → Основное → «Где показывать меню»):
  * `top` («Сверху: значки, списки выпадают»): top bar with 💬 Чаты, 👥 Персонажи, 📖 Лорбуки (dropdown sheets), 🔍 Поиск по всем чатам, 🪄 Помощник, ⚙ Настройки.
  * `side` («Сбоку: панель слева»): left sidebar / tablet drawer.
  * Switch/fold via `ui_action`: `set_menu_mode` (`{mode:"top"|"side"}`), `set_menu_folded` (`{folded:true|false}`), `open_sheet` (`{section:"chats"|"characters"|"lorebooks"|null}` — also unfolds sidebar in `side` mode!).
- Open chat topbar: ‹ На главную · Title (click to rename, `PUT /chats/{id}`) · SpendingBar · Profile chip (`POST /profiles/{id}/apply`) · Model chip (`PUT /chats/{id}/meta {model}`) · 👥 Участники (`open_members`) · 📝 Заметки (`open_notes`) · ⋯ меню чата (Режим чтения `set_reading_mode`, Сменить роли `PUT /chats/{id}/roles`, Вид чата `set_chat_view`, Скачать чат).
- Chat bottom bar (single compact row above «Напишите сообщение…»):
  * «Дописать» (`POST /chats/{id}/continue-message`) / «Ответить» (`POST /chats/{id}/continue`)
  * «Пусть поговорят» (`POST /chats/{id}/talk`, when 2+ characters)
  * «Ответит ▾» collapsible menu: pick specific character (`POST /chats/{id}/continue {speaker:char_id}`), «Рассказчик» (`{role:"system"}`), «За меня» (`POST /chats/{id}/impersonate`).
  * Composer: `POST /chats/{id}/send {text, reply_role?, images?, speaker?}`, `POST /chats/{id}/stop`, mic dictation button (STT), ✨ prompt enhancer button (when enabled in Дополнения → «Улучшение промпта»).
- Scrolling & display shortcuts via `ui_action`: `scroll_to_message {message_id, depth?, on_path?}`, `scroll_to_bottom`, `scroll_to_top`, `open_branches {message_id}`, `open_plugin_window {plugin_id}`, `set_chat_view`, `set_chat_density`, `set_chat_font_size`, `set_thinking_display`, `set_message_actions`, `set_show_hidden_notes`, `set_composer_text`.
- Message controls: role badge (`PUT /chats/{id}/roles`), ‹/› swipes (`PUT /messages/{id}/swipe {index}`), ↻ regenerate (`POST /chats/{id}/regenerate`), Изменить (`PUT /messages/{id} {content}`), Скрыть от модели (`PUT /messages/{id} {exclude_from_prompt:true|false}`), Ветки (`GET /messages/{id}/branches`, `POST /chats/{id}/branch {leaf_id, exact?}`), Что видела модель (`GET /messages/{id}/prompt` or `ui_action open_prompt {message_id}`), Заметка (`POST /chats/{id}/message-notes`), Удалить (`DELETE /messages/{id}`), Удалить вариант (`DELETE /messages/{id}/swipes/{index}`).
- Bulk text/regex replacement across chat messages: use `replace_in_chat` (1 atomic call with undo!).

2. ALL 12 SETTINGS TABS (`ui_action(action="open_settings", payload={"tab": "<id>"})` + `GET/PUT /settings`):
- `main` («Основное»):
  * Menu placement (`ui_action set_menu_mode`), `default_me` (character id for «это я»), `user_name` (name for {{user}}), `open_new_bubble` (bool), `character_history` (bool), `skip_delete_confirm` (bool), `skip_confirms` (dict).
- `connections` («Подключения»):
  * IMPORTANT: Text streaming is ALWAYS ON automatically for all connections — there is NO streaming toggle setting in White House.
  * Connections: `GET/POST/PUT/DELETE /connections`, `GET /connections/{id}/models`, `POST /connections/{id}/inspect`, `POST /connections/{id}/probe`. Keys are write-only and closed to the assistant.
  * Model params (`temperature`, `top_p`, `max_tokens`, `max_context_tokens`, `reasoning_effort`, `thinking_budget`, etc.) live ONLY on connections (`PUT /connections/{id} {params:{...}}` — send full `params` object!), NEVER in presets.
  * Profiles: `GET/POST/PUT/DELETE /profiles`, `POST /profiles/{id}/apply`.
  * Parallel generation: `GET/PUT /parallel`. Instruct templates: `GET/POST/PUT/DELETE /templates`.
  * Speech-to-text (STT / «Распознавание речи»): configured inside Connections tab (browser Web Speech API or OpenAI-compatible `/audio/transcriptions`). STT API keys are closed to the assistant.
- `spending` («Расход»): `GET/PUT /spending/settings` (display flags, currency, limits, custom prices), `GET /spending/report`, `GET /spending?chat={id}`.
- `prompt` («Промпт»):
  * Presets: `GET/POST/PUT/DELETE /presets` (built-in preset cannot be edited directly; copy with `POST /presets {name, from}`).
  * Bubble search settings: `PUT /settings {retrieval:{...}}`. Global author's notes: `/notes?scope=global`.
- `lore` («Лорбуки»):
  * Global lorebooks: `switch_lorebook(id, where="everywhere", on=true|false)`.
  * Lorebook budget/search/recursion settings: `PUT /settings {lorebooks:{...}}`.
  * Per-chat lore order: `PUT /chats/{id}/lore-order`.
- `look` («Оформление»):
  * BUILT-IN COLORED TEXT (quotes, asterisks, custom marks — ALWAYS use `PUT /settings` `text_colors`, NEVER HTML regex!):
    `text_colors`: array of `{"open": "\"", "close": "\"", "color": "#ff85b8", "on": true}` (empty `color` = theme default).
  * `chat_density`: `"compact"` | `"roomy"`. `chat_font_size`: `null` or `13..26`.
  * `chat_view`: `"bubbles"` | `"document"`.
  * `thinking_display`: `"folded"` | `"open"` | `"hidden"`.
  * `message_actions`: `"menu"` | `"always"`; `message_pinned`: list of action ids.
  * `reading_hide_seconds`: `0..120` (0 = never auto-hide composer in reading mode).
  * `notes_display`: `"few"` | `"all"`; `notes_shown`: integer.
  * `character_themes`: `{character_id: theme_id}` (per-character theme override).
  * Themes: `list_themes`, `make_theme`, `read_theme_file`, `write_theme_file`, `delete_theme_file`, `set_theme`, `set_theme_colors`, `delete_theme`, `check_theme_script`.
- `regex` («Регекс»):
  * `GET /regex`, `GET /regex/rules?scope=global|character|preset&owner=...`, `POST /regex/rules`, `PUT /regex/rules/{id}`, `DELETE /regex/rules/{id}`, `POST /regex/rules/{id}/copy`, `PUT /regex/order`, `POST /regex/try`, `POST /regex/import`, `POST /regex/messages/{id}/original`.
  * Rule fields: `{scope, owner, name, enabled, find, replace, trim, places:["user"|"assistant"|"reasoning"|"lore"], when:"display"|"prompt"|"both"|"stored", min_depth, max_depth, run_on_edit, macros:"none"|"raw"|"escaped", render_html}`.
  * Live streaming stored-regex setting: `PUT /settings {regex_live: true|false}`.
  * IMPORTANT: For coloring text inside quotes/marks, use `settings.text_colors` (Look tab), NOT `render_html` regex!
- `pictures` («Картинки»): `GET /assets`, image generation settings in `PUT /settings`.
- `plugins` («Дополнения»): `GET /plugins`, `POST /plugins/command {chat_id, text}`, `POST /plugins/{id}/actions/{name}`. Built-in extensions include `memory`, `spelling`, `enhancer` («Улучшение промпта» — pre-processes only the current outgoing prompt via a lightweight model), `translate`, `thoughts`, `dice`. Installing/toggling plugins is user-only in Settings → Дополнения.
- `skills` («Инструкции»): `list_skills`, `read_skill`, `create_skill`, `copy_skill`, `update_skill`, `delete_skill`, `install_skill`.
- `changes` («Изменения»): `GET /changes`.
- `backups` («Копии»): `GET/POST /backups`, `PUT /backups/settings`, `GET /doctor`, `POST /doctor/fix`, `drive_guide` (restoring a backup & Google Drive sign-in are user-only).

3. OTHER CORE ROUTES:
- Groups (folders for chats/characters/lorebooks): `GET /groups?kind=chat|character|lorebook`, `POST /groups {kind, name}`, `POST /groups/assign {kind, item_ids, group_id}`, `PUT /groups/{id} {name}`, `DELETE /groups/{id}`.
- Chat members & speakers: `GET/POST/PUT/DELETE /chats/{id}/members`, `POST /chats/{id}/members/{char_id}/replace`, `PUT /chats/{id}/speakers`.
- Author's notes: `GET /chats/{id}/notes`, `GET /notes?scope=global|character|chat&owner_id=...`, `POST/PUT/DELETE /notes`, `GET/POST /chats/{id}/message-notes`, `PUT/DELETE /message-notes/{id}`.
- Global & chat search: `GET /search?q=...`, `GET /chats/{id}/search?q=...`.
- For any less-common route, call `app_routes(filter="...")` and execute via `app_call`."""

# Short version for planner / writer so they stay grounded without bloating context
APP_MAP_SHORT = """WHITE HOUSE QUICK FACTS:
- Direct UI control (no screenshots): use `list_chats`, `search_messages`, `open_chat` (opens chat & jumps to message), `ui_state` to inspect the open page, and `ui_action` to open any screen/settings tab/editor, toggle menu mode (`top`/`side`), chat look/reading mode, or click/fill controls.
- Coloring quotes/marks: ALWAYS use `PUT /settings` `text_colors` (`[{open, close, color, on}]`), NEVER `render_html` regex.
- Model params (`temperature`, `max_tokens`, `max_context_tokens`, etc.) live on connections (`PUT /connections/{id}`), NOT in presets. Text streaming is always on (no toggle).
- Bulk chat text/regex replacement: use `replace_in_chat` (1 atomic call with undo).
- Built-in themes cannot be edited directly (`make_theme` first); built-in presets cannot be edited (`POST /presets {name, from}` first)."""
