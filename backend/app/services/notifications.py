"""SMS notifications with a log, idempotency and delivery tracking.

Every text goes through ``NotificationService.send``:

1. A ``notifications`` row is inserted first, with a unique idempotency key
   (for example ``sms:booking_confirmation:RR-7KQ2MX``). If that key exists
   already, nothing is sent again: retries, cancelled tool calls and repeated
   status changes never produce duplicate texts.
2. The message is handed to Twilio (status ``queued``) with a status callback.
   A failure is recorded as ``failed`` with Twilio's error code. It never
   affects the booking that triggered it.
3. ``POST /sms/status`` (Twilio-signed) records ``sent``, ``delivered``,
   ``undelivered`` or ``failed``. Statuses only move forward, because Twilio
   callbacks can arrive out of order. Only ``delivered`` means delivered.
"""

from __future__ import annotations

from dataclasses import dataclass

from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import models as m
from app.events.publisher import EventPublisher
from app.services.bookings import Booking
from app.services.sms import SmsError, SmsSender
from app.utils.budget import take_daily
from app.utils.logging import get_logger

log = get_logger("app.services.notifications")

# Twilio message status → our status.
TWILIO_STATUS = {
    "accepted": "queued",
    "scheduled": "queued",
    "queued": "queued",
    "sending": "queued",
    "sent": "sent",
    "delivered": "delivered",
    "read": "delivered",
    "undelivered": "undelivered",
    "failed": "failed",
    "canceled": "failed",
}
RANK = {"pending": 0, "queued": 1, "sent": 2, "delivered": 3, "undelivered": 3, "failed": 3}


@dataclass(frozen=True)
class NotificationResult:
    status: str  # pending | queued | sent | delivered | undelivered | failed
    duplicate: bool  # True: this notification had already been sent (nothing new was sent)
    message_sid: str | None = None
    error: str | None = None


class NotificationService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        sms: SmsSender | None,
        events: EventPublisher | None = None,
        *,
        redis: Redis | None = None,
        daily_limit: int = 0,
    ) -> None:
        self._sessions = sessionmaker
        self.sms = sms
        self._events = events
        self._redis = redis
        self._daily_limit = daily_limit

    @property
    def enabled(self) -> bool:
        return self.sms is not None

    async def send(
        self,
        *,
        kind: str,
        call_sid: str,
        body: str,
        idempotency_key: str,
        booking_reference: str | None = None,
    ) -> NotificationResult:
        async with self._sessions() as session, session.begin():
            call = await session.scalar(select(m.Call).where(m.Call.call_sid == call_sid))
            booking_id = (
                await session.scalar(select(m.Booking.id).where(m.Booking.reference == booking_reference))
                if booking_reference
                else None
            )
            inserted = await session.execute(
                pg_insert(m.Notification)
                .values(
                    call_id=call.id if call else None,
                    booking_id=booking_id,
                    kind=kind,
                    to_masked=call.caller_masked if call else "unknown",
                    status="pending",
                    idempotency_key=idempotency_key[:80],
                )
                .on_conflict_do_nothing(index_elements=[m.Notification.idempotency_key])
                .returning(m.Notification.id)
            )
            notification_id = inserted.scalar_one_or_none()
        if notification_id is None:
            async with self._sessions() as session:
                existing = await session.scalar(
                    select(m.Notification).where(m.Notification.idempotency_key == idempotency_key[:80])
                )
            assert existing is not None  # noqa: S101 - the conflict proves it exists
            return NotificationResult(existing.status, True, existing.provider_message_sid, existing.error_code)

        if self.sms is None:
            await self._finish(notification_id, "failed", error="sms_disabled")
            return NotificationResult("failed", False, None, "sms_disabled")
        if not await self._within_daily_budget():
            await self._finish(notification_id, "failed", error="daily_limit")
            await self._publish(kind, call_sid, booking_reference, "failed")
            return NotificationResult("failed", False, None, "daily_limit")
        try:
            sent = await self.sms.send_to_caller(call_sid, body)
        except SmsError as exc:
            await self._finish(notification_id, "failed", error=str(exc)[:16])
            await self._publish(kind, call_sid, booking_reference, "failed")
            return NotificationResult("failed", False, None, str(exc))
        status = TWILIO_STATUS.get(sent.status, "queued")
        await self._finish(notification_id, status, message_sid=sent.sid)
        await self._publish(kind, call_sid, booking_reference, status)
        return NotificationResult(status, False, sent.sid)

    async def _within_daily_budget(self) -> bool:
        if self._redis is None:
            return True
        try:
            allowed = await take_daily(self._redis, "sms", self._daily_limit)
        except Exception as exc:  # noqa: BLE001 - fail closed: every text costs money
            log.warning("sms.budget_unavailable", error_type=type(exc).__name__)
            return False
        if not allowed:
            log.warning("sms.daily_budget_reached", limit=self._daily_limit)
        return allowed

    async def _finish(
        self, notification_id: object, status: str, *, message_sid: str | None = None, error: str | None = None
    ) -> None:
        async with self._sessions() as session, session.begin():
            await session.execute(
                update(m.Notification)
                .where(m.Notification.id == notification_id)
                .values(status=status, provider_message_sid=message_sid, error_code=error)
            )

    async def record_status(self, message_sid: str, twilio_status: str, error_code: str | None = None) -> bool:
        """Apply a Twilio status callback. Returns False if unknown or out of date."""
        status = TWILIO_STATUS.get(twilio_status.lower())
        if status is None:
            return False
        lower = [s for s, r in RANK.items() if r < RANK[status]]
        async with self._sessions() as session, session.begin():
            result = await session.execute(
                update(m.Notification)
                .where(m.Notification.provider_message_sid == message_sid, m.Notification.status.in_(lower))
                .values(status=status, error_code=(error_code or None))
                .returning(m.Notification.kind, m.Notification.booking_id)
            )
            row = result.first()
        if row is None:
            return False
        log.info("sms.status", message_sid=message_sid, status=status, error_code=error_code)
        if self._events is not None:
            await self._events.publish(
                "notification.status", message_sid=message_sid, notification=row[0], status=status
            )
        return True

    async def notify_status(self, booking: Booking, previous: str) -> None:
        """Dispatch listener: text a status change to callers who opted in (once per status)."""
        if booking.status not in TEXTED_STATUSES or not self.enabled:
            return
        async with self._sessions() as session:
            opted_in = await session.scalar(
                select(m.Booking.sms_updates).where(m.Booking.reference == booking.reference)
            )
        if not opted_in:
            return
        await self.send(
            kind="cancellation" if booking.status == "CANCELLED" else "status_update",
            call_sid=booking.call_sid,
            body=status_text(booking.reference, booking.status),
            idempotency_key=f"sms:{booking.status.lower()}:{booking.reference}",
            booking_reference=booking.reference,
        )

    async def _publish(self, kind: str, call_sid: str, reference: str | None, status: str) -> None:
        if self._events is not None:
            await self._events.publish(
                "notification.sent", notification=kind, call_sid=call_sid, booking_reference=reference, status=status
            )


# --------------------------------------------------------------------------- message texts

STATUS_TEXT = {
    "ASSIGNED": "A provider has accepted your request.",
    "EN_ROUTE": "Your provider is on the way.",
    "ARRIVED": "Your provider has arrived.",
    "COMPLETED": "Your service is complete. Thank you for using RescueRoute.",
    "CANCELLED": "Your booking has been cancelled.",
    "FAILED": "We could not complete your booking. Please call us back.",
}
# Status updates texted to callers who opted in (kept short: each text costs money).
TEXTED_STATUSES = ("EN_ROUTE", "ARRIVED", "COMPLETED", "CANCELLED", "FAILED")
FOOTER = " Demo: simulated service. Reply STOP to opt out."


def confirmation_text(
    *, reference: str, service: str, provider: str, price: float, currency: str, eta_minutes: int
) -> str:
    service_words = service.replace("_", " ")
    return (
        f"RescueRoute: booking {reference} confirmed. {service_words.capitalize()} by {provider}. "
        f"Estimated price {price:.0f} {currency}, estimated arrival about {eta_minutes} min." + FOOTER
    )


def status_text(reference: str, status: str) -> str:
    return f"RescueRoute {reference}: {STATUS_TEXT[status]}" + FOOTER
