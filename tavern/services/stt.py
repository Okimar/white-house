"""Speech-to-text (STT) settings and transcription proxy.

Supports:
- `off`: voice dictation disabled (default);
- `browser`: client-side Web Speech API (zero server upload, no key);
- `openai`: any OpenAI-compatible `/audio/transcriptions` endpoint (OpenAI Whisper / gpt-4o-mini-transcribe,
  Groq Whisper, local faster-whisper / whisper.cpp / Speaches), reusing either an existing connection's
  URL/key/proxy or a dedicated URL + write-only secret stored in `ctx.secrets`.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from tavern.context import AppContext
from tavern.errors import AppError, Conflict, NotFound

KEY = "stt"
SECRET_KEY = "stt_api_key"
PROVIDERS = ("off", "browser", "openai")
MAX_AUDIO_BYTES = 25 * 1024 * 1024
TIMEOUT = 60.0
DEFAULT_MODEL = "whisper-1"

transport: httpx.AsyncBaseTransport | None = None  # tests replace network transport


def defaults() -> dict[str, Any]:
    return {"provider": "off", "connection_id": "", "url": "", "model": DEFAULT_MODEL, "language": ""}


def check(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise AppError("STT settings must be an object")
    clean = defaults()
    provider = str(raw.get("provider") or "off")
    if provider not in PROVIDERS:
        raise AppError(f"provider must be one of: {', '.join(PROVIDERS)}")
    clean["provider"] = provider

    conn_id = str(raw.get("connection_id") or "").strip()
    if len(conn_id) > 100:
        raise AppError("Invalid connection_id")
    clean["connection_id"] = conn_id

    url = str(raw.get("url") or "").strip()
    if url and not re.match(r"^https?://\S+$", url):
        raise AppError("STT URL must start with http:// or https://")
    clean["url"] = url[:500]

    model = str(raw.get("model") or DEFAULT_MODEL).strip()
    if len(model) > 200:
        raise AppError("STT model name is too long")
    clean["model"] = model or DEFAULT_MODEL

    lang = str(raw.get("language") or "").strip()
    if lang and not re.match(r"^[a-zA-Z-]{2,12}$", lang):
        raise AppError("STT language must be a short code like 'ru' or 'en' (or empty for auto)")
    clean["language"] = lang
    return clean


def get_settings(ctx: AppContext) -> dict[str, Any]:
    try:
        return check(ctx.settings.get(KEY) or {})
    except AppError:
        return defaults()


def public_settings(ctx: AppContext) -> dict[str, Any]:
    return {**get_settings(ctx), "has_key": bool(ctx.secrets.get(SECRET_KEY))}


def save_settings(ctx: AppContext, raw: Any) -> dict[str, Any]:
    settings = check(raw)
    if settings["connection_id"]:
        ctx.connections.get(settings["connection_id"])  # raises NotFound for invalid id
    ctx.settings.set(KEY, settings)
    if isinstance(raw, dict) and "api_key" in raw:
        key = str(raw.get("api_key") or "").strip()
        if key:
            ctx.secrets.set(SECRET_KEY, key)
        else:
            ctx.secrets.delete(SECRET_KEY)
    return public_settings(ctx)


def _endpoint_url(base_url: str) -> str:
    clean = base_url.rstrip("/")
    if clean.endswith("/audio/transcriptions"):
        return clean
    return f"{clean}/audio/transcriptions"


def _resolve_target(ctx: AppContext, settings: dict[str, Any]) -> tuple[str, str, str]:
    """Return (endpoint_url, api_key, proxy)."""
    if settings["connection_id"]:
        try:
            conn = ctx.connections.get(settings["connection_id"])
        except NotFound:
            raise Conflict("Выбранное подключение для STT удалено. Обновите настройки распознавания речи.") from None
        keys = ctx.providers.keys(conn["id"])
        first = next((k for k in keys if k.get("key")), keys[0] if keys else {})
        return _endpoint_url(settings["url"] or conn["base_url"]), str(first.get("key") or ""), str(first.get("proxy") or "")
    if not settings["url"]:
        raise Conflict("Укажите подключение или адрес сервиса STT в Настройках → Подключения → Распознавание речи.")
    return _endpoint_url(settings["url"]), str(ctx.secrets.get(SECRET_KEY) or ""), ""


async def transcribe(
    ctx: AppContext,
    audio: bytes,
    *,
    filename: str = "recording.webm",
    content_type: str = "audio/webm",
    language: str = "",
) -> dict[str, Any]:
    if not audio:
        raise AppError("Пустая аудиозапись", code="empty_audio")
    if len(audio) > MAX_AUDIO_BYTES:
        raise AppError("Аудиозапись превышает 25 МБ", code="audio_too_large")
    settings = get_settings(ctx)
    if settings["provider"] != "openai":
        raise Conflict("Серверное распознавание речи выключено. Выберите OpenAI-совместимый сервис в Настройках → Подключения.")
    url, api_key, proxy = _resolve_target(ctx, settings)
    lang = (language or settings["language"] or "").strip()
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    data: dict[str, str] = {"model": settings["model"] or DEFAULT_MODEL}
    if lang:
        data["language"] = lang
    safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", filename or "recording.webm")[:80] or "recording.webm"
    files = {"file": (safe_name, audio, content_type or "application/octet-stream")}
    client_kw: dict[str, Any] = {"timeout": TIMEOUT}
    if transport is not None:
        client_kw["transport"] = transport
    elif proxy:
        client_kw["proxy"] = proxy
    try:
        async with httpx.AsyncClient(**client_kw) as client:
            resp = await client.post(url, headers=headers, data=data, files=files)
    except httpx.HTTPError as exc:
        raise AppError(f"Не удалось связаться с сервисом распознавания речи: {exc}", code="stt_failed") from None
    if resp.status_code >= 400:
        detail = ""
        try:
            body = resp.json()
            err = body.get("error") if isinstance(body, dict) else None
            detail = (err.get("message") if isinstance(err, dict) else str(err or "")) or ""
        except ValueError:
            detail = resp.text[:240]
        raise AppError(f"Сервис распознавания речи вернул {resp.status_code}: {detail}".strip(), code="stt_failed")
    try:
        parsed = resp.json()
        text = str(parsed.get("text") or "").strip() if isinstance(parsed, dict) else ""
    except ValueError:
        text = resp.text.strip()
    return {"text": text}
