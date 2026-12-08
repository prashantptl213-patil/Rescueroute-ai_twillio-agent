"""Outbound call trigger: the system rings a phone and connects it to the agent.

For callers who cannot dial the Twilio number (an international call they
cannot pay for, a judge abroad). Twilio places the call; when it is answered,
Twilio requests ``/voice/incoming`` exactly as for an incoming call, with
``Direction=outbound-api``, and the same agent, limits and budgets apply.

Guards, because placing calls costs money and could be abused:

- off unless ``ENABLE_OUTBOUND_CALLS=true``;
- operator token required;
- only numbers on ``OUTBOUND_CALL_ALLOWLIST`` can be rung (no premium-rate numbers);
- the per-caller rate limit is applied to the number before Twilio is asked;
- each request is audited with the number masked.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from twilio.rest import Client

from app.api.auth import Operator
from app.config import Settings
from app.database import models as m
from app.dependencies import get_redis, settings_dependency
from app.memory.rate_limit import RateLimiter
from app.utils.logging import get_logger
from app.utils.privacy import mask_phone

router = APIRouter(prefix="/api/calls", tags=["calls"])
log = get_logger("app.api.outbound")


class OutboundCall(BaseModel):
    to: str = Field(pattern=r"^\+[1-9][0-9]{7,14}$", description="E.164 number on OUTBOUND_CALL_ALLOWLIST")


def place_call(settings: Settings, to: str) -> str:
    """Ask Twilio to ring ``to``; returns the new CallSid. Synchronous (Twilio SDK)."""
    origin = settings.public_origin
    client = Client(settings.twilio_account_sid, settings.twilio_auth_token.get_secret_value())  # type: ignore[union-attr]
    call = client.calls.create(
        to=to,
        from_=settings.twilio_phone_number,
        url=f"{origin}/voice/incoming",
        method="POST",
        status_callback=f"{origin}/voice/status",
        status_callback_method="POST",
        status_callback_event=["initiated", "ringing", "answered", "completed"],
        timeout=30,
    )
    return str(call.sid)


@router.post("/outbound", status_code=status.HTTP_202_ACCEPTED)
async def start_outbound_call(
    body: OutboundCall,
    request: Request,
    operator: Operator,
    settings: Annotated[Settings, Depends(settings_dependency)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> dict[str, Any]:
    if not settings.enable_outbound_calls:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Outbound calls are not enabled")
    if settings.missing_for("voice") or not settings.public_origin:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Twilio or PUBLIC_BASE_URL is not configured")
    if body.to not in settings.outbound_numbers:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This number is not on OUTBOUND_CALL_ALLOWLIST")
    limiter = RateLimiter(
        redis,
        prefix="outbound",
        limit=settings.caller_rate_limit,
        window_seconds=settings.caller_rate_window_seconds,
        pepper=settings.identity_pepper,
    )
    if not await limiter.hit(body.to):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many calls to this number; try again later")

    dialer = getattr(request.app.state, "outbound_dialer", place_call)
    try:
        call_sid = await asyncio.wait_for(asyncio.to_thread(dialer, settings, body.to), timeout=15)
    except Exception as exc:
        log.warning("call.outbound_failed", to=mask_phone(body.to), error_type=type(exc).__name__)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Twilio did not accept the call") from exc

    log.info("call.outbound", call_sid=call_sid, to=mask_phone(body.to), operator=operator)
    database = getattr(request.app.state, "database", None)
    if database is not None:
        try:
            async with database.sessionmaker() as session, session.begin():
                session.add(
                    m.AuditLog(
                        actor=operator,
                        action="call.outbound",
                        entity_type="call",
                        entity_id=call_sid,
                        details={"to": mask_phone(body.to)},
                    )
                )
        except Exception as exc:  # noqa: BLE001 - the call is already placed; the log line above records it
            log.warning("call.outbound_audit_failed", error_type=type(exc).__name__)
    return {"call_sid": call_sid, "to": mask_phone(body.to), "status": "ringing"}
