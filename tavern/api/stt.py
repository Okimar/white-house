"""Speech-to-text (STT) settings and audio transcription routes."""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tavern.api.util import ctx_of, json_body, read_body
from tavern.services import stt


async def get_settings(request: Request) -> JSONResponse:
    return JSONResponse(stt.public_settings(ctx_of(request)))


async def put_settings(request: Request) -> JSONResponse:
    return JSONResponse(stt.save_settings(ctx_of(request), await json_body(request)))


async def transcribe(request: Request) -> JSONResponse:
    blob = await read_body(request, stt.MAX_AUDIO_BYTES)
    name = request.query_params.get("name", "recording.webm")
    language = request.query_params.get("language", "")
    content_type = request.headers.get("content-type", "audio/webm").split(";")[0].strip()
    result = await stt.transcribe(ctx_of(request), blob, filename=name, content_type=content_type, language=language)
    return JSONResponse(result)


routes = [
    Route("/stt/settings", get_settings, methods=["GET"]),
    Route("/stt/settings", put_settings, methods=["PUT"]),
    Route("/stt/transcribe", transcribe, methods=["POST"]),
]
