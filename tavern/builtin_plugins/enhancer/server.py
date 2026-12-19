"""Prompt enhancer: preprocess only the current outgoing user draft via a lightweight model.

Stored chat history is NEVER modified. Only the outgoing prompt of the current turn (`job.prompt_input.rewritten`)
receives the polished text (and outgoing prompt regex rules still run on it so encodings like Braille blanks stay intact).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from tavern.errors import AppError
from tavern.providers.base import ChatMessage
from tavern.services import regex as regex_service

PREPARE_TTL = 120.0
MAX_INPUT_CHARS = 20_000
MAX_TOKENS = 4096

DEFAULT_SYSTEM = (
    "Ты редактор текста для ролевой игры. Получив черновик сообщения пользователя, исправь опечатки "
    "и грамматические ошибки, сделай формулировки яснее и естественнее, и при необходимости мягко "
    "перефразируй резкие или проблемные сочетания слов, сохраняя смысл, тон и сюжетное намерение. "
    "Верни ТОЛЬКО готовый текст сообщения без пояснений, кавычек и комментариев."
)


class EnhancerError(AppError):
    code = "enhancer_failed"
    status = 502


def build_system_prompt(settings: dict[str, Any]) -> str:
    base = str(settings.get("system_prompt") or "").strip() or DEFAULT_SYSTEM
    extra = str(settings.get("extra_injection") or "").strip()
    if not extra:
        return base
    return f"{base}\n\n{extra}"


def clean_output(text: str) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def setup(api: Any) -> None:
    prepared: dict[str, dict[str, Any]] = {}

    def _prune() -> None:
        now = time.monotonic()
        for cid in [k for k, v in prepared.items() if now - v["at"] > PREPARE_TTL]:
            prepared.pop(cid, None)

    async def act_prepare(payload: dict[str, Any]) -> dict[str, Any]:
        """{chat_id, text} -> run lightweight model on current draft only and stage it for the next outgoing reply."""
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            raise EnhancerError("Нет текста для улучшения")
        raw = text.strip()
        if len(raw) > MAX_INPUT_CHARS:
            raise EnhancerError(f"Текст слишком длинный для предобработки (максимум {MAX_INPUT_CHARS} символов)")
        chat_id = str(payload.get("chat_id") or "")
        settings = api.settings
        system = build_system_prompt(settings)
        llm = api.llm(
            connection_id=str(settings.get("connection") or ""),
            model=str(settings.get("model") or ""),
            chat_id=chat_id or None,
            background=False,
        )
        # Strictly ONLY the system instruction (+ persistent injection) and the current draft — zero chat history.
        parts: list[str] = []
        async for event in llm.stream([ChatMessage("system", system), ChatMessage("user", raw)], max_tokens=MAX_TOKENS):
            if event.kind == "text":
                parts.append(event.text)
        improved = clean_output("".join(parts))
        if not improved:
            raise EnhancerError("Лёгкая модель вернула пустой ответ")
        _prune()
        if chat_id:
            prepared[chat_id] = {"raw": raw, "improved": improved, "at": time.monotonic()}
        return {"ok": True, "improved": improved, "changed": improved != raw}

    async def on_before_generate(job: Any) -> None:
        _prune()
        chat_id = str(job.chat.get("id") or "")
        staged = prepared.pop(chat_id, None)
        if not staged or job.prompt_input is None:
            return
        # Apply exclusively to the current outgoing user message (never older history).
        target = next((m for m in reversed(job.history) if m.get("role") == "user"), None)
        if not target:
            return
        current_raw = str(target.get("content") or "").strip()
        # Note: stored regex rules may have altered target["content"]; compare against original if present.
        if current_raw != staged["raw"]:
            meta = target.get("swipe_meta") or {}
            orig = str(meta.get("regex_before") or "").strip()
            if orig and orig != staged["raw"]:
                return
            if not orig and current_raw != staged["raw"]:
                return
        improved = staged["improved"]
        # Re-run outgoing prompt regex rules (e.g. Braille blanks) only on this rewritten message.
        try:
            char_name = str((job.card or {}).get("name") or "")
            rewritten_map, _, _, _ = await asyncio.to_thread(
                regex_service.prompt_texts,
                api.ctx,
                job.chat,
                [{**target, "content": improved}],
                [],
                char_name,
                job.user_name,
            )
            final_text = rewritten_map.get(target["id"], improved)
        except Exception:  # noqa: BLE001 - fall back to improved text without breaking the reply
            api.log.debug("Could not re-apply prompt regex to enhanced message", exc_info=True)
            final_text = improved
        job.prompt_input.rewritten[target["id"]] = final_text
        job.meta["enhanced_prompt"] = improved
        job.run.trace("enhancer", original_len=len(staged["raw"]), enhanced_len=len(improved))

    api.action("prepare", act_prepare)
    api.on("chat.before_generate", on_before_generate)
