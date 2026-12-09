"""Human handoff: a spoken summary for the human agent, and a record of the transfer.

When the caller is transferred, Twilio dials ``HUMAN_HANDOFF_NUMBER``. Before
the two are connected, the person who answers hears a short "whisper": what
the caller needs, whether they are safe, the vehicle, the location and any
booking. The caller does not hear it. The summary is built from the backend's
own call state, never from the model's free text. It is kept in Redis under
a random token for 10 minutes. The whisper URL is Twilio-signed like every
other webhook.
"""

from __future__ import annotations

import secrets

from fastapi import APIRouter, Request, Response
from redis.asyncio import Redis
from twilio.twiml.voice_response import VoiceResponse

from app.agent.state import CallState, SafetyStatus
from app.utils.logging import get_logger
from app.voice.twilio_signature import TwilioForm

router = APIRouter(prefix="/voice", tags=["voice"])
log = get_logger("app.voice.handoff")

WHISPER_PREFIX = "rr:handoff:"
WHISPER_TTL_S = 600


def handoff_summary(state: CallState | None, reason: str | None = None) -> str:
    if state is None:
        return "A caller needs roadside assistance. No details were collected."
    parts = []
    service = state.service_category.value.replace("_", " ") if state.service_category else "roadside help"
    parts.append(f"The caller needs {service}.")
    if state.safety == SafetyStatus.UNSAFE:
        parts.append("The caller may not be safe and was told to call emergency services.")
    elif state.safety == SafetyStatus.SAFE:
        parts.append("They said they are safe.")
    if state.issue_summary:
        parts.append(f"Problem: {state.issue_summary[:120]}.")
    vehicle = " ".join(filter(None, [state.vehicle.colour, state.vehicle.make, state.vehicle.model]))
    if vehicle:
        parts.append(f"Vehicle: {vehicle}.")
    if state.location:
        parts.append(f"Confirmed location: {state.location.label[:140]}.")
    if state.booking_reference:
        spelled = " ".join(state.booking_reference.replace("-", ""))
        parts.append(f"Booking {spelled}, status {(state.booking_status or 'unknown').lower()}.")
    if reason:
        parts.append(f"Reason for transfer: {reason[:120]}.")
    return " ".join(parts)


async def store_whisper(redis: Redis, summary: str) -> str:
    token = secrets.token_urlsafe(18)
    await redis.set(WHISPER_PREFIX + token, summary, ex=WHISPER_TTL_S)
    return token


@router.post("/handoff-whisper/{token}", response_class=Response)
async def handoff_whisper(token: str, form: TwilioForm, request: Request) -> Response:
    redis: Redis = request.app.state.redis
    summary = await redis.get(WHISPER_PREFIX + token) if len(token) <= 64 else None
    if isinstance(summary, bytes):
        summary = summary.decode()
    response = VoiceResponse()
    response.say(
        "RescueRoute A I transfer. " + (summary or "No summary is available.") + " Connecting you to the caller now.",
        language="en-US",
    )
    log.info("handoff.whisper_played", found=summary is not None)
    return Response(content=str(response), media_type="application/xml")
