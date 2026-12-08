"""Browser calls: talk to the agent from the website, no phone needed.

The browser speaks the same protocol as a Twilio Media Stream (``start``,
``media`` with 8 kHz μ-law audio, ``mark``, ``stop``) and receives the same
messages back (``media``, ``mark``, ``clear``). So a browser call runs through
exactly the same bridge, agent, tools and metrics as a phone call.

1. ``POST /api/web-calls`` admits a call: feature switch, optional access
   code, per-address limit, daily call budget, capacity. It returns a call
   SID and a single-use stream token.
2. The browser opens ``/ws/web-call`` and sends ``start`` with the token.

Differences from a phone call: there is no phone number, so the agent does
not offer texts, location links or a transfer to a human (see
``CallBridge(channel="web")``); the time limit is ``WEB_CALL_MAX_SECONDS``;
and the end of the call is sent to the browser as an ``ended`` message
instead of spoken TwiML.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from contextlib import suppress
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, Field
from redis.asyncio import Redis

from app.config import Settings
from app.dependencies import get_call_registry, get_redis, settings_dependency
from app.memory.rate_limit import RateLimiter
from app.utils.budget import take_daily
from app.utils.logging import get_logger
from app.voice.call_bridge import StreamStart
from app.voice.call_lifecycle import CallLifecycleStore
from app.voice.session_manager import CallSessionRegistry
from app.voice.twilio_stream import START_TIMEOUT_SECONDS, _close, _receive_start, run_call
from app.voice.twiml import BUSY_MESSAGE, DROPPED_MESSAGE, FAILURE_MESSAGE, TIME_LIMIT_MESSAGE

router = APIRouter(tags=["web-call"])
log = get_logger("app.voice.web_call")

WEB_CALL_PATH = "/ws/web-call"
POLICY_VIOLATION = 1008

_ENDED_MESSAGES = {
    "gemini_unavailable": FAILURE_MESSAGE,
    "gemini_closed": DROPPED_MESSAGE,
    "malformed_stream": DROPPED_MESSAGE,
    "server_shutdown": DROPPED_MESSAGE,
    "max_duration": TIME_LIMIT_MESSAGE,
}


class WebCallRequest(BaseModel):
    access_code: str | None = Field(default=None, max_length=100)


def _origin_allowed(settings: Settings, origin: str | None) -> bool:
    """Requests from a browser must come from the dashboard's origin; non-browser clients send none."""
    return origin is None or origin.rstrip("/") in settings.frontend_origins


def _lifecycle(app_state: Any, settings: Settings) -> CallLifecycleStore:
    return CallLifecycleStore(
        app_state.redis,
        ttl_seconds=settings.session_ttl_seconds,
        stale_after_seconds=max(settings.max_call_duration_seconds, settings.web_call_max_seconds) * 2,
    )


@router.get("/api/web-calls/config")
async def web_call_config(settings: Annotated[Settings, Depends(settings_dependency)]) -> dict[str, Any]:
    """What the website needs to show the call button (no secrets)."""
    return {
        "enabled": settings.enable_web_calls and settings.google_api_key is not None,
        "access_code_required": settings.web_call_access_code is not None,
        "max_seconds": settings.web_call_max_seconds,
        "demo_region": settings.demo_region_name,
        "phone_number": settings.twilio_phone_number,
    }


@router.post("/api/web-calls", status_code=status.HTTP_201_CREATED)
async def start_web_call(
    body: WebCallRequest,
    request: Request,
    settings: Annotated[Settings, Depends(settings_dependency)],
    redis: Annotated[Redis, Depends(get_redis)],
    registry: Annotated[CallSessionRegistry, Depends(get_call_registry)],
) -> dict[str, Any]:
    if not settings.enable_web_calls:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Browser calls are not enabled")
    if not _origin_allowed(settings, request.headers.get("origin")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Unknown origin")
    if settings.google_api_key is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The voice agent is not configured")
    expected = settings.web_call_access_code
    if expected is not None and not secrets.compare_digest(
        (body.access_code or "").strip().encode(), expected.get_secret_value().encode()
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Wrong access code")

    client = request.client.host if request.client else "unknown"
    limiter = RateLimiter(
        redis,
        prefix="webcall",
        limit=settings.web_call_rate_limit,
        window_seconds=settings.caller_rate_window_seconds,
        pepper=settings.identity_pepper,
    )
    if not await limiter.hit(client):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many calls from this address; try again later")
    if not registry.has_capacity():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, BUSY_MESSAGE)
    if not await take_daily(redis, "calls", settings.max_calls_per_day):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Today's call limit has been reached")

    call_sid = "CA" + secrets.token_hex(16)
    calls = _lifecycle(request.app.state, settings)
    await calls.record_web_call(call_sid)
    token = await calls.issue_stream_token(call_sid)
    log.info("web_call.admitted", call_sid=call_sid)
    return {"call_sid": call_sid, "token": token, "path": WEB_CALL_PATH, "max_seconds": settings.web_call_max_seconds}


class _WebEnding:
    """Tells the browser how the call ended (the page shows it; there is no TwiML to speak)."""

    def __init__(self, websocket: WebSocket) -> None:
        self._ws = websocket

    async def _send(self, reason: str, message: str | None) -> None:
        with suppress(Exception):  # the browser may already have hung up
            await self._ws.send_text(json.dumps({"event": "ended", "reason": reason, "message": message}))

    async def busy(self) -> None:
        await self._send("busy", BUSY_MESSAGE)

    async def finished(self, reason: str, state: Any) -> None:
        message = _ENDED_MESSAGES.get(reason) or (DROPPED_MESSAGE if reason.startswith("error:") else None)
        await self._send(reason, message)


@router.websocket(WEB_CALL_PATH)
async def web_call_stream(websocket: WebSocket) -> None:
    app_state = websocket.app.state
    settings: Settings = app_state.settings
    if not settings.enable_web_calls or not _origin_allowed(settings, websocket.headers.get("origin")):
        await websocket.close(code=POLICY_VIOLATION)  # before accept(): the handshake is refused with 403
        return
    calls = _lifecycle(app_state, settings)
    await websocket.accept()
    try:
        start: StreamStart = await asyncio.wait_for(_receive_start(websocket), START_TIMEOUT_SECONDS)
    except (TimeoutError, ValueError, KeyError, WebSocketDisconnect, json.JSONDecodeError) as exc:
        log.warning("web_call.bad_start", error_type=type(exc).__name__)
        await _close(websocket, POLICY_VIOLATION)
        return
    structlog.contextvars.bind_contextvars(call_sid=start.call_sid, stream_sid=start.stream_sid, channel="web")
    try:
        token_ok = await calls.consume_stream_token(start.call_sid, start.custom_parameters.get("token"))
    except Exception as exc:  # noqa: BLE001 - cannot verify, so do not admit
        log.error("web_call.token_check_failed", error_type=type(exc).__name__)
        token_ok = False
    if not token_ok:
        log.warning("web_call.token_invalid")
        await _close(websocket, POLICY_VIOLATION)
        return

    # Browser calls get their own (usually shorter) time limit; everything else is the same agent.
    web_settings = settings.model_copy(update={"max_call_duration_seconds": settings.web_call_max_seconds})
    await run_call(
        websocket,
        app_state,
        calls,
        start,
        _WebEnding(websocket),
        channel="web",
        final_status="completed",
        settings=web_settings,
    )
