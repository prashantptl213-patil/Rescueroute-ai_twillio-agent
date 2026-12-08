"""Twilio Voice HTTP webhooks.

* ``POST /voice/incoming`` - the phone number's "A call comes in" URL. Returns TwiML.
* ``POST /voice/status``   - the phone number's "Call status changes" URL.

Both require a valid Twilio signature. ``/voice/incoming`` always answers with
valid TwiML once the signature is verified: if anything else fails (bad
parameters, Redis down), the caller hears an apology instead of Twilio's
generic "application error" message.
"""

from __future__ import annotations

from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy import update
from twilio.twiml.voice_response import VoiceResponse

from app.config import Settings
from app.database import models as m
from app.dependencies import get_call_registry, get_redis, settings_dependency
from app.memory.rate_limit import RateLimiter
from app.schemas.twilio import TERMINAL_STATUSES, StatusCallback, VoiceWebhook
from app.utils.budget import take_daily
from app.utils.logging import get_logger
from app.utils.privacy import caller_key, mask_phone
from app.voice.call_lifecycle import CallLifecycleStore
from app.voice.session_manager import CallSessionRegistry
from app.voice.twilio_signature import TwilioForm
from app.voice.twiml import busy_twiml, failure_twiml, greeting_twiml, media_stream_twiml, rate_limited_twiml

router = APIRouter(prefix="/voice", tags=["voice"])
log = get_logger("app.voice.webhook")

TWIML_MEDIA_TYPE = "application/xml"


def lifecycle_store(
    redis: Annotated[Redis, Depends(get_redis)], settings: Annotated[Settings, Depends(settings_dependency)]
) -> CallLifecycleStore:
    return CallLifecycleStore(
        redis, ttl_seconds=settings.session_ttl_seconds, stale_after_seconds=settings.max_call_duration_seconds * 2
    )


def twiml(response: VoiceResponse) -> Response:
    return Response(content=str(response), media_type=TWIML_MEDIA_TYPE)


@router.post("/incoming", response_class=Response)
async def incoming_call(
    form: TwilioForm,
    settings: Annotated[Settings, Depends(settings_dependency)],
    calls: Annotated[CallLifecycleStore, Depends(lifecycle_store)],
    registry: Annotated[CallSessionRegistry, Depends(get_call_registry)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> Response:
    try:
        call = VoiceWebhook.model_validate(dict(form))
    except ValidationError as exc:
        log.error("call.incoming.invalid_params", fields=[".".join(map(str, e["loc"])) for e in exc.errors()])
        return twiml(failure_twiml())
    if (call.direction or "").startswith("outbound"):
        # A call we placed (app/api/outbound.py): the person we rang is "To", our number is "From".
        call = call.model_copy(update={"from_number": call.to_number, "to_number": call.from_number})

    structlog.contextvars.bind_contextvars(call_sid=call.call_sid)
    log.info(
        "call.incoming",
        from_number=mask_phone(call.from_number),
        to_number=call.to_number,
        direction=call.direction,
        status=call.call_status,
        caller_region=", ".join(filter(None, [call.caller_city, call.caller_state, call.caller_country])) or None,
        pipeline=settings.voice_pipeline,
    )

    try:
        await calls.record_incoming(call)
        key = caller_key(call.from_number, settings.identity_pepper)
        if key:
            await calls.set_fields(call.call_sid, caller_key=key)
    except Exception as exc:  # noqa: BLE001 - tracking must never block answering the call
        log.error("call.lifecycle.store_failed", error_type=type(exc).__name__)

    if settings.voice_pipeline == "greeting":
        return twiml(greeting_twiml())

    if call.from_number and not await _within_rate_limit(redis, settings, call.from_number):
        log.warning("call.rate_limited", from_number=mask_phone(call.from_number))
        return twiml(rate_limited_twiml(settings.emergency_number))

    if not registry.has_capacity():
        log.warning("call.rejected_busy", active_calls=registry.active_count)
        return twiml(busy_twiml())
    if settings.google_api_key is None:
        log.error("call.gemini_not_configured")
        return twiml(failure_twiml())
    if not await _within_daily_budget(redis, settings):
        log.warning("call.daily_budget_reached", limit=settings.max_calls_per_day)
        return twiml(busy_twiml())
    try:
        token = await calls.issue_stream_token(call.call_sid)
    except Exception as exc:  # noqa: BLE001 - without a token the stream cannot be admitted
        log.error("call.stream_token_failed", error_type=type(exc).__name__)
        return twiml(failure_twiml())
    return twiml(media_stream_twiml(settings.public_ws_origin, token))  # type: ignore[arg-type]


async def _within_rate_limit(redis: Redis, settings: Settings, number: str) -> bool:
    limiter = RateLimiter(
        redis,
        prefix="caller",
        limit=settings.caller_rate_limit,
        window_seconds=settings.caller_rate_window_seconds,
        pepper=settings.identity_pepper,
    )
    try:
        return await limiter.hit(number)
    except Exception as exc:  # noqa: BLE001 - fail open: never refuse a caller because Redis hiccuped
        log.warning("call.rate_limit_unavailable", error_type=type(exc).__name__)
        return True


async def _store_final_status(request: Request, call_sid: str, call_status: str) -> None:
    """Twilio's final status arrives after the call was archived (when its media stream ended)."""
    database = getattr(request.app.state, "database", None)
    if database is None:
        return
    try:
        async with database.sessionmaker() as session, session.begin():
            await session.execute(update(m.Call).where(m.Call.call_sid == call_sid).values(status=call_status))
    except Exception as exc:  # noqa: BLE001 - the Redis lifecycle already holds the status
        log.warning("call.final_status_store_failed", error_type=type(exc).__name__)


async def _within_daily_budget(redis: Redis, settings: Settings) -> bool:
    try:
        return await take_daily(redis, "calls", settings.max_calls_per_day)
    except Exception as exc:  # noqa: BLE001 - fail open: never refuse a caller because Redis hiccuped
        log.warning("call.budget_unavailable", error_type=type(exc).__name__)
        return True


@router.post("/status", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def call_status(
    request: Request,
    form: TwilioForm,
    calls: Annotated[CallLifecycleStore, Depends(lifecycle_store)],
) -> Response:
    try:
        callback = StatusCallback.model_validate(dict(form))
    except ValidationError as exc:
        log.warning("call.status.invalid_params", fields=[".".join(map(str, e["loc"])) for e in exc.errors()])
        # 204 anyway: Twilio retrying a malformed callback cannot fix it.
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    structlog.contextvars.bind_contextvars(call_sid=callback.call_sid)
    try:
        applied = await calls.record_status(callback)
    except Exception as exc:  # noqa: BLE001
        log.error("call.lifecycle.store_failed", error_type=type(exc).__name__, status=callback.call_status)
        # 503 lets Twilio's retry policy try again once Redis is back.
        return Response(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)

    log.info(
        "call.status",
        status=callback.call_status,
        duration_seconds=callback.call_duration,
        sequence=callback.sequence_number,
        applied=applied,
    )
    if applied and callback.call_status in TERMINAL_STATUSES:
        await _store_final_status(request, callback.call_sid, callback.call_status)
    events = getattr(request.app.state, "events", None)
    if applied and events is not None:
        await events.publish(
            "call.status",
            call_sid=callback.call_sid,
            status=callback.call_status,
            duration_seconds=callback.call_duration,
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
