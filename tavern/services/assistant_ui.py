"""Direct structured UI bridge for the assistant (no screenshots).

Flow: `ui_state` / `ui_action` calls `request(ctx, action, payload)`. It creates a random
single-use id, emits SSE notice `assistant_ui {id, action, payload}` to open pages, and waits
for the page (web/core/assistantUi.js) to execute it directly in Preact/DOM and POST JSON to
`/api/assistant/ui/{id}` (`accept()`). Fast (<50ms typical), zero images, zero canvas rendering.

Only ids the server generated and is still waiting on are accepted, once. The route lives under
`/assistant`, which `app_call` blocks, so the assistant cannot forge responses to itself.
"""

from __future__ import annotations

import asyncio
import secrets
import weakref
from dataclasses import dataclass, field
from typing import Any

from tavern.context import AppContext
from tavern.errors import AppError, NotFound

TIMEOUT = 6.0  # seconds; DOM/state operations normally complete in <50ms
MAX_RESULT_BYTES = 256 * 1024

ACTIONS = frozenset({
    "state",
    "go_home",
    "open_chat",
    "create_new_chat",
    "open_settings",
    "close_dialogs",
    "open_character",
    "open_character_chats",
    "open_lorebook",
    "open_members",
    "open_notes",
    "open_search",
    "open_search_in_chat",
    "open_prompt",
    "open_branches",
    "open_sheet",
    "open_new_chat_picker",
    "open_plugin_window",
    "set_menu_mode",
    "set_menu_folded",
    "set_reading_mode",
    "set_show_hidden_notes",
    "set_chat_view",
    "set_chat_density",
    "set_chat_font_size",
    "set_thinking_display",
    "set_message_actions",
    "set_composer_text",
    "scroll_to_message",
    "scroll_to_bottom",
    "scroll_to_top",
    "click",
    "set_input",
})


class NoPage(Exception):
    """No browser page is open, or it did not answer in time."""


class BadUiReply(AppError):
    code = "bad_ui_reply"


@dataclass
class _Pending:
    action: str
    future: asyncio.Future[dict[str, Any]] = field(default_factory=lambda: asyncio.get_running_loop().create_future())


_registries: weakref.WeakKeyDictionary[Any, dict[str, _Pending]] = weakref.WeakKeyDictionary()


def _pending(ctx: AppContext) -> dict[str, _Pending]:
    return _registries.setdefault(ctx.notices, {})


async def request(ctx: AppContext, action: str, payload: dict[str, Any] | None = None, *,
                  timeout: float | None = None) -> dict[str, Any]:
    """Send a structured UI read/action to the open page and wait for its JSON answer."""
    if action not in ACTIONS:
        raise NoPage(f"Unknown UI action {action!r}. Available: {', '.join(sorted(ACTIONS))}")
    if not ctx.notices.listeners:
        raise NoPage("Нет открытой страницы приложения в браузере (подключите вкладку, чтобы управлять интерфейсом напрямую).")
    pending = _Pending(action)
    ident = secrets.token_urlsafe(16)
    registry = _pending(ctx)
    registry[ident] = pending
    ctx.notices.emit("assistant_ui", id=ident, action=action, payload=payload or {})
    try:
        return await asyncio.wait_for(asyncio.shield(pending.future), timeout or TIMEOUT)
    except asyncio.TimeoutError:
        raise NoPage(
            f"Страница не ответила на команду интерфейса «{action}» за {int(timeout or TIMEOUT)} с "
            "(возможно, вкладка свёрнута или закрыта)."
        ) from None
    finally:
        registry.pop(ident, None)


def accept(ctx: AppContext, ident: str, data: Any) -> None:
    """Resolve a pending UI request with the page's JSON result."""
    pending = _pending(ctx).get(ident)
    if pending is None or pending.future.done():
        raise NotFound("Нет такого запроса интерфейса (выполнен или истёк)")
    if not isinstance(data, dict):
        raise BadUiReply("Ответ интерфейса должен быть JSON-объектом")
    if data.get("error"):
        pending.future.set_exception(NoPage(str(data["error"])[:300]))
        return
    pending.future.set_result(data)
