"""Bookings (Phase 5: Redis; Phase 6/8 move them to PostgreSQL with transactions).

Creation is idempotent per quote: the quote ID is the idempotency key, so a
repeated or retried ``create_booking`` returns the same booking instead of
creating a second one.
"""

from __future__ import annotations

import json
import secrets
import time
from dataclasses import asdict, dataclass

from redis.asyncio import Redis

from app.agent.state import Confirmation, Quote

# No 0/O, 1/I/L: references are read aloud and typed from SMS.
_REFERENCE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
BOOKING_TTL_SECONDS = 7 * 24 * 3600


def new_reference() -> str:
    return "RR-" + "".join(secrets.choice(_REFERENCE_ALPHABET) for _ in range(6))


@dataclass
class Booking:
    reference: str
    call_sid: str
    quote_id: str
    provider_id: str
    provider_name: str
    service: str
    price: float
    currency: str
    eta_minutes: int
    status: str
    confirmed_by: str
    created_at: float
    simulated: bool = True


class BookingStore:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    @staticmethod
    def _key(reference: str) -> str:
        return f"rr:booking:{reference}"

    @staticmethod
    def _quote_key(quote_id: str) -> str:
        return f"rr:booking:quote:{quote_id}"

    async def create(self, call_sid: str, quote: Quote, confirmation: Confirmation) -> tuple[Booking, bool]:
        """Returns (booking, created). ``created`` is False when the quote was already booked."""
        reference = new_reference()
        claimed = await self._redis.set(self._quote_key(quote.quote_id), reference, nx=True, ex=BOOKING_TTL_SECONDS)
        if not claimed:
            existing = await self._redis.get(self._quote_key(quote.quote_id))
            booking = await self.get(existing.decode() if isinstance(existing, bytes) else existing)
            if booking is None:
                raise RuntimeError("booking for quote is being created")
            return booking, False
        booking = Booking(
            reference=reference,
            call_sid=call_sid,
            quote_id=quote.quote_id,
            provider_id=quote.provider_id,
            provider_name=quote.provider_name,
            service=quote.service.value,
            price=quote.price,
            currency=quote.currency,
            eta_minutes=quote.eta_minutes,
            status="CONFIRMED",
            confirmed_by=confirmation.method,
            created_at=time.time(),
        )
        await self._redis.set(self._key(reference), json.dumps(asdict(booking)), ex=BOOKING_TTL_SECONDS)
        return booking, True

    async def get(self, reference: str | None) -> Booking | None:
        if not reference:
            return None
        raw = await self._redis.get(self._key(reference))
        return Booking(**json.loads(raw)) if raw else None

    async def set_status(self, booking: Booking, status: str) -> Booking:
        booking.status = status
        await self._redis.set(self._key(booking.reference), json.dumps(asdict(booking)), ex=BOOKING_TTL_SECONDS)
        return booking
