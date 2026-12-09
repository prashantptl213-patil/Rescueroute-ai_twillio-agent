"""``/ws/media``: the WebSocket Twilio opens for a bidirectional Media Stream.

A connection is admitted only if all three checks pass:

1. **Signature**: the handshake carries a valid ``X-Twilio-Signature``.
   Twilio's docs do not say whether the signed URL uses ``wss://`` or
   ``https://``, and they suggest trying a trailing ``/``; all four forms are
   tried against the configured public origin, and the matching form is logged.
2. **Account**: the ``start`` message names our Twilio account.
3. **Stream token**: the single-use token issued by ``/voice/incoming`` for
   this Call SID is presented in ``customParameters``. This binds the stream to
   a call we answered and stops replays.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from typing import Any, Protocol

import structlog
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from twilio.request_validator import SIGNATURE_HEADER, SIGNATURE_SETTINGS_HEADER

from app.config import Settings
from app.database.repositories.audit import record_audit
from app.utils.logging import get_logger
from app.voice.call_archive import archive_finished_call
from app.voice.call_bridge import CallBridge, StreamStart
from app.voice.call_control import CallRedirector
from app.voice.call_lifecycle import CallLifecycleStore
from app.voice.handoff import handoff_summary, store_whisper
from app.voice.session_manager import CallLimitReachedError, CallSessionRegistry
from app.voice.twilio_signature import is_valid_signature
from app.voice.twiml import (
    MEDIA_STREAM_PATH,
    busy_twiml,
    dropped_twiml,
    failure_twiml,
    handoff_twiml,
    time_limit_twiml,
)

router = APIRouter(tags=["voice"])
log = get_logger("app.voice.stream")

START_TIMEOUT_SECONDS = 10
POLICY_VIOLATION = 1008

# Why a call ended → what the caller should hear (if they are still on the line).
_EXIT_TWIML = {
    "gemini_unavailable": failure_twiml,
    "gemini_closed": dropped_twiml,
    "malformed_stream": dropped_twiml,
    "server_shutdown": dropped_twiml,
    "max_duration": time_limit_twiml,
}


def _signature_candidates(settings: Settings) -> list[str]:
    origins = [o for o in (settings.public_ws_origin, settings.public_origin) if o]
    return [origin + MEDIA_STREAM_PATH + suffix for origin in origins for suffix in ("", "/")]


def handshake_is_signed(settings: Settings, websocket: WebSocket) -> bool:
    signature = websocket.headers.get(SIGNATURE_HEADER)
    settings_header = websocket.headers.get(SIGNATURE_SETTINGS_HEADER)
    for url in _signature_candidates(settings):
        if is_valid_signature(settings, url, {}, signature, settings_header):
            log.info("stream.signature_ok", signed_url=url)
            return True
    log.warning("stream.signature_invalid", has_signature=signature is not None)
    return False


async def _receive_start(websocket: WebSocket) -> StreamStart:
    """Read messages until ``start`` (Twilio sends ``connected`` first)."""
    for _ in range(5):
        message: dict[str, Any] = json.loads(await websocket.receive_text())
        if message.get("event") == "start":
            return StreamStart.from_message(message)
    raise ValueError("no start message")


@router.websocket(MEDIA_STREAM_PATH)
async def media_stream(websocket: WebSocket) -> None:
    app_state = websocket.app.state
    settings: Settings = app_state.settings
    redirect_call: CallRedirector = app_state.call_redirector
    calls = CallLifecycleStore(
        app_state.redis,
        ttl_seconds=settings.session_ttl_seconds,
        stale_after_seconds=settings.max_call_duration_seconds * 2,
    )

    if settings.twilio_auth_token is None or settings.public_origin is None:
        log.error("stream.not_configured")
        await websocket.close(code=POLICY_VIOLATION)
        return
    if not handshake_is_signed(settings, websocket):
        # Closing before accept() rejects the handshake with HTTP 403.
        await websocket.close(code=POLICY_VIOLATION)
        return

    await websocket.accept()
    try:
        start = await asyncio.wait_for(_receive_start(websocket), START_TIMEOUT_SECONDS)
    except (TimeoutError, ValueError, KeyError, WebSocketDisconnect) as exc:
        log.warning("stream.bad_start", error_type=type(exc).__name__)
        await _close(websocket)
        return

    structlog.contextvars.bind_contextvars(call_sid=start.call_sid, stream_sid=start.stream_sid)
    if settings.twilio_account_sid and start.account_sid != settings.twilio_account_sid:
        log.warning("stream.wrong_account")
        await _close(websocket, POLICY_VIOLATION)
        return
    try:
        token_ok = await calls.consume_stream_token(start.call_sid, start.custom_parameters.get("token"))
    except Exception as exc:  # noqa: BLE001 - cannot verify, so do not admit
        log.error("stream.token_check_failed", error_type=type(exc).__name__)
        token_ok = False
    if not token_ok:
        log.warning("stream.token_invalid")
        await redirect_call(settings, start.call_sid, str(failure_twiml()))
        await _close(websocket, POLICY_VIOLATION)
        return

    ending = _TwilioEnding(app_state, settings, redirect_call, start.call_sid)
    await run_call(websocket, app_state, calls, start, ending)


class CallEnding(Protocol):
    """How a call's end is delivered to the person: Twilio TwiML for phone calls, a message for browser calls."""

    async def busy(self) -> None: ...

    async def finished(self, reason: str, state: Any) -> None: ...


class _TwilioEnding:
    def __init__(self, app_state: Any, settings: Settings, redirect_call: CallRedirector, call_sid: str) -> None:
        self._app_state, self._settings, self._redirect, self._call_sid = app_state, settings, redirect_call, call_sid

    async def busy(self) -> None:
        await self._redirect(self._settings, self._call_sid, str(busy_twiml()))

    async def finished(self, reason: str, state: Any) -> None:
        settings = self._settings
        if reason == "handoff" and settings.human_handoff_number:
            whisper_url = await prepare_handoff(self._app_state, settings, self._call_sid, state)
            transferred = await self._redirect(
                settings,
                self._call_sid,
                str(handoff_twiml(settings.human_handoff_number, settings.twilio_phone_number, whisper_url)),
            )
            log.info("stream.handoff", transferred=transferred)
            return
        exit_twiml = _EXIT_TWIML.get(reason) or (_EXIT_TWIML["gemini_closed"] if reason.startswith("error:") else None)
        if exit_twiml is not None:
            # Speak a clear message instead of leaving the caller in silence.
            await self._redirect(settings, self._call_sid, str(exit_twiml()))


# A browser call that ended for one of these reasons never really took place: record it as failed.
FAILED_END_REASONS = frozenset({"gemini_unavailable", "malformed_stream", "unknown"})


async def run_call(
    websocket: WebSocket,
    app_state: Any,
    calls: CallLifecycleStore,
    start: StreamStart,
    ending: CallEnding,
    *,
    channel: str = "phone",
    final_status: str | None = None,
    settings: Settings | None = None,
) -> None:
    """Run an admitted call through the agent, archive it, and tell the person how it ended."""
    settings = settings or app_state.settings
    registry: CallSessionRegistry = app_state.call_registry
    caller, key = "anonymous", None
    with suppress(Exception):
        record = await calls.get(start.call_sid) or {}
        caller, key = record.get("from_masked") or caller, record.get("caller_key")
    bridge = CallBridge(
        websocket=websocket,
        start=start,
        settings=settings,
        live_factory=app_state.live_factory,
        calls=calls,
        tools=getattr(app_state, "tools", None),
        caller=caller,
        caller_key=key,
        channel=channel,
    )
    try:
        await registry.register(bridge)
    except CallLimitReachedError as exc:
        log.warning("stream.rejected", reason=str(exc))
        await ending.busy()
        await _close(websocket)
        return

    log.info("stream.started", active_calls=registry.active_count, channel=channel)
    events = getattr(app_state, "events", None)
    if events is not None:
        await events.publish("call.started", call_sid=start.call_sid, caller=caller, channel=channel)
    reason = "unknown"
    try:
        reason = await bridge.run()
    finally:
        await registry.unregister(start.call_sid)
        if final_status is not None:
            # No Twilio status callback will come (browser call): record the end ourselves.
            status = "failed" if reason in FAILED_END_REASONS else final_status
            with suppress(Exception):
                await calls.mark_finished(start.call_sid, status)
        # Shielded and tracked: shutdown waits for it before closing PostgreSQL and Redis.
        archive = asyncio.create_task(
            archive_finished_call(app_state, calls, start.call_sid, bridge.workflow_state, reason), name="call_archive"
        )
        pending: set[asyncio.Task[None]] = getattr(app_state, "pending_archives", set())
        pending.add(archive)
        archive.add_done_callback(pending.discard)
        await asyncio.shield(archive)
    await ending.finished(reason, bridge.workflow_state)
    await _close(websocket)


async def _close(websocket: WebSocket, code: int = 1000) -> None:
    with suppress(RuntimeError, WebSocketDisconnect):
        await websocket.close(code=code)


async def prepare_handoff(app_state: Any, settings: Settings, call_sid: str, state: Any) -> str | None:
    """Store the summary for the human agent's whisper and record the handoff (event, audit). Best effort."""
    summary = handoff_summary(state, getattr(state, "handoff_reason", None))
    whisper_url = None
    try:
        token = await store_whisper(app_state.redis, summary)
        whisper_url = f"{settings.public_origin}/voice/handoff-whisper/{token}" if settings.public_origin else None
    except Exception as exc:  # noqa: BLE001 - transfer anyway, without the whisper
        log.warning("handoff.whisper_store_failed", error_type=type(exc).__name__)
    events = getattr(app_state, "events", None)
    if events is not None:
        await events.publish("call.handoff", call_sid=call_sid, summary=summary)
    database = getattr(app_state, "database", None)
    if database is not None:
        try:
            await record_audit(
                database.sessionmaker, actor="agent", action="call.handoff", entity_type="call", entity_id=call_sid,
                details={"summary": summary},
            )  # fmt: skip
        except Exception as exc:  # noqa: BLE001
            log.warning("handoff.audit_failed", error_type=type(exc).__name__)
    return whisper_url
