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
from fastapi import APIRouter, Depends, Response, status
from pydantic import ValidationError
from redis.asyncio import Redis
from twilio.twiml.voice_response import VoiceResponse

from app.config import Settings
from app.dependencies import get_redis, settings_dependency
from app.schemas.twilio import StatusCallback, VoiceWebhook
from app.utils.logging import get_logger
from app.utils.privacy import mask_phone
from app.voice.call_lifecycle import CallLifecycleStore
from app.voice.twilio_signature import TwilioForm

router = APIRouter(prefix="/voice", tags=["voice"])
log = get_logger("app.voice.webhook")

TWIML_MEDIA_TYPE = "application/xml"
LANGUAGE = "en-US"

GREETING = (
    "Hello, you have reached RescueRoute, an A.I. roadside assistance agent. "
    "This is a hackathon demonstration. Service providers are simulated, and no real vehicle will be sent."
)
SAFETY_NOTICE = "If you or anyone else is in danger, please hang up and call your local emergency number now."
PHASE1_TEST_MESSAGE = "Your call reached our server successfully. The voice assistant is not switched on yet. Goodbye."
FAILURE_MESSAGE = (
    "Sorry, RescueRoute is having a technical problem and cannot take your call right now. "
    "If you are in danger, please hang up and call your local emergency number."
)


def lifecycle_store(
    redis: Annotated[Redis, Depends(get_redis)], settings: Annotated[Settings, Depends(settings_dependency)]
) -> CallLifecycleStore:
    return CallLifecycleStore(
        redis, ttl_seconds=settings.session_ttl_seconds, stale_after_seconds=settings.max_call_duration_seconds * 2
    )


def twiml(response: VoiceResponse) -> Response:
    return Response(content=str(response), media_type=TWIML_MEDIA_TYPE)


def greeting_twiml() -> VoiceResponse:
    """Phase 1 pipeline: disclose, give the safety notice, confirm connectivity, hang up."""
    response = VoiceResponse()
    response.say(GREETING, language=LANGUAGE)
    response.pause(length=1)
    response.say(SAFETY_NOTICE, language=LANGUAGE)
    response.pause(length=1)
    response.say(PHASE1_TEST_MESSAGE, language=LANGUAGE)
    response.hangup()
    return response


def failure_twiml() -> VoiceResponse:
    response = VoiceResponse()
    response.say(FAILURE_MESSAGE, language=LANGUAGE)
    response.hangup()
    return response


@router.post("/incoming", response_class=Response)
async def incoming_call(
    form: TwilioForm,
    settings: Annotated[Settings, Depends(settings_dependency)],
    calls: Annotated[CallLifecycleStore, Depends(lifecycle_store)],
) -> Response:
    try:
        call = VoiceWebhook.model_validate(dict(form))
    except ValidationError as exc:
        log.error("call.incoming.invalid_params", fields=[".".join(map(str, e["loc"])) for e in exc.errors()])
        return twiml(failure_twiml())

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
    except Exception as exc:  # noqa: BLE001 - tracking must never block answering the call
        log.error("call.lifecycle.store_failed", error_type=type(exc).__name__)

    return twiml(greeting_twiml())


@router.post("/status", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def call_status(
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
    return Response(status_code=status.HTTP_204_NO_CONTENT)
