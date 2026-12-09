"""Bookings in PostgreSQL.

``create`` runs one transaction: upsert the call and its service request,
record the quote as ACCEPTED, reserve provider capacity with a conditional
``UPDATE`` (so two calls can never both take a provider's last slot), insert
the booking, its first status-history row and an audit entry. The quote is
unique per booking and the idempotency key is unique too, so a retried or
duplicated request returns the existing booking instead of creating another.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.state import CallState, Confirmation, Quote
from app.database import models as m

# No 0/O, 1/I/L: references are read aloud and typed from SMS.
REFERENCE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
# Statuses that still hold a provider slot.
ACTIVE_STATUSES = ("CONFIRMED", "ASSIGNED", "EN_ROUTE", "ARRIVED", "IN_PROGRESS")
# Allowed transitions (Phase 8 drives the dispatch lifecycle through these).
TRANSITIONS: dict[str, set[str]] = {
    "REQUESTED": {"QUOTED", "CANCELLED", "FAILED"},
    "QUOTED": {"CONFIRMED", "CANCELLED", "FAILED"},
    "CONFIRMED": {"ASSIGNED", "CANCELLED", "FAILED"},
    "ASSIGNED": {"EN_ROUTE", "CANCELLED", "FAILED"},
    "EN_ROUTE": {"ARRIVED", "CANCELLED", "FAILED"},
    "ARRIVED": {"IN_PROGRESS", "CANCELLED", "FAILED"},
    "IN_PROGRESS": {"COMPLETED", "FAILED"},
    "COMPLETED": set(),
    "CANCELLED": set(),
    "FAILED": set(),
}


def new_reference() -> str:
    return "RR-" + "".join(secrets.choice(REFERENCE_ALPHABET) for _ in range(6))


class ProviderUnavailableError(Exception):
    """The provider has no free capacity (or is no longer available)."""


class InvalidTransitionError(Exception):
    pass


class QuoteNotValidError(Exception):
    """The quote cannot be booked: it expired, was superseded, or belongs to another call."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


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


class BookingStore(Protocol):
    async def create(self, state: CallState, quote: Quote, confirmation: Confirmation) -> tuple[Booking, bool]: ...
    async def get(self, reference: str | None) -> Booking | None: ...
    async def set_status(
        self, booking: Booking, status: str, *, actor: str = "agent", note: str | None = None
    ) -> Booking: ...


def _to_dto(row: m.Booking, call_sid: str, quote_code: str, provider: m.Provider) -> Booking:
    return Booking(
        reference=row.reference,
        call_sid=call_sid,
        quote_id=quote_code,
        provider_id=provider.code,
        provider_name=provider.name,
        service=row.category,
        price=float(row.price),
        currency=row.currency,
        eta_minutes=row.eta_minutes,
        status=row.status,
        confirmed_by=row.confirmation_method,
        created_at=row.created_at.timestamp(),
        simulated=row.simulated,
    )


async def upsert_call(session: AsyncSession, call_sid: str, caller_masked: str, caller_key: str | None = None) -> Any:
    updates: dict[str, Any] = {"updated_at": datetime.now(UTC)}
    if caller_key:
        updates["caller_key"] = caller_key
    stmt = (
        pg_insert(m.Call)
        .values(call_sid=call_sid, caller_masked=caller_masked, caller_key=caller_key)
        .on_conflict_do_update(index_elements=[m.Call.call_sid], set_=updates)
        .returning(m.Call.id)
    )
    return (await session.execute(stmt)).scalar_one()


async def upsert_service_request(session: AsyncSession, call_id: Any, state: CallState) -> Any:
    loc = state.location
    values = {
        "call_id": call_id,
        "category": (state.service_category.value if state.service_category else "other"),
        "issue_summary": state.issue_summary,
        "safety_status": state.safety.value,
        "vehicle": state.vehicle.model_dump(exclude_none=True, exclude={"plate"}),
        "location_label": loc.label if loc else None,
        "latitude": loc.latitude if loc else None,
        "longitude": loc.longitude if loc else None,
        "location_source": loc.source if loc else None,
        "location_details": loc.details if loc else None,
    }
    stmt = (
        pg_insert(m.ServiceRequest)
        .values(**values)
        .on_conflict_do_update(
            index_elements=[m.ServiceRequest.call_id],
            set_={k: v for k, v in values.items() if k != "call_id"} | {"updated_at": datetime.now(UTC)},
        )
        .returning(m.ServiceRequest.id)
    )
    return (await session.execute(stmt)).scalar_one()


class PgBookingStore:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessionmaker

    async def save_quote(self, state: CallState, quote: Quote) -> None:
        """Record a generated quote (status OPEN); earlier open quotes of the call are superseded."""
        async with self._sessions() as session, session.begin():
            call_id = await upsert_call(session, state.call_sid, state.caller, state.caller_key)
            request_id = await upsert_service_request(session, call_id, state)
            provider_id = await session.scalar(select(m.Provider.id).where(m.Provider.code == quote.provider_id))
            if provider_id is None:
                raise ProviderUnavailableError(quote.provider_id)
            await session.execute(
                update(m.ServiceQuote)
                .where(m.ServiceQuote.service_request_id == request_id, m.ServiceQuote.status == "OPEN")
                .values(status="SUPERSEDED")
            )
            session.add(
                m.ServiceQuote(
                    code=quote.quote_id,
                    service_request_id=request_id,
                    provider_id=provider_id,
                    category=quote.service.value,
                    price=Decimal(str(quote.price)),
                    currency=quote.currency,
                    eta_minutes=quote.eta_minutes,
                    eta_source=quote.eta_source,
                    expires_at=datetime.fromtimestamp(quote.expires_at, UTC),
                    simulated=quote.simulated,
                )
            )

    async def create(self, state: CallState, quote: Quote, confirmation: Confirmation) -> tuple[Booking, bool]:
        idempotency_key = f"booking:{state.call_sid}:{quote.quote_id}"
        existing = await self._by_idempotency_key(idempotency_key)
        if existing is not None:
            return existing, False
        try:
            async with self._sessions() as session, session.begin():
                call_id = await upsert_call(session, state.call_sid, state.caller, state.caller_key)
                request_id = await upsert_service_request(session, call_id, state)
                quote_row = await session.scalar(
                    select(m.ServiceQuote).where(m.ServiceQuote.code == quote.quote_id).with_for_update()
                )
                if quote_row is not None:
                    # Revalidate inside the transaction (row locked): same call, still open, not expired.
                    if quote_row.service_request_id != request_id:
                        raise QuoteNotValidError("other_call")
                    if quote_row.status != "OPEN":
                        raise QuoteNotValidError(quote_row.status.lower())
                    if quote_row.expires_at <= datetime.now(UTC):
                        raise QuoteNotValidError("expired")
                if quote_row is None:  # quote saved by an older process or lost: record it now
                    if quote.expired():
                        raise QuoteNotValidError("expired")
                    await session.flush()
                    provider_id = await session.scalar(
                        select(m.Provider.id).where(m.Provider.code == quote.provider_id)
                    )
                    if provider_id is None:
                        raise ProviderUnavailableError(quote.provider_id)
                    quote_row = m.ServiceQuote(
                        code=quote.quote_id,
                        service_request_id=request_id,
                        provider_id=provider_id,
                        category=quote.service.value,
                        price=Decimal(str(quote.price)),
                        currency=quote.currency,
                        eta_minutes=quote.eta_minutes,
                        eta_source=quote.eta_source,
                        expires_at=datetime.fromtimestamp(quote.expires_at, UTC),
                    )
                    session.add(quote_row)
                    await session.flush()
                # Atomic capacity check-and-take: fails if another booking took the last slot.
                reserved = await session.execute(
                    update(m.Provider)
                    .where(
                        m.Provider.id == quote_row.provider_id,
                        m.Provider.is_available.is_(True),
                        m.Provider.current_active_jobs < m.Provider.max_active_jobs,
                        # Recheck the provider still offers this service.
                        select(m.ProviderService.id)
                        .where(
                            m.ProviderService.provider_id == m.Provider.id,
                            m.ProviderService.category == quote.service.value,
                        )
                        .exists(),
                    )
                    .values(current_active_jobs=m.Provider.current_active_jobs + 1)
                    .returning(m.Provider.id)
                )
                if reserved.scalar_one_or_none() is None:
                    raise ProviderUnavailableError(quote.provider_id)
                quote_row.status = "ACCEPTED"
                booking = m.Booking(
                    reference=new_reference(),
                    quote_id=quote_row.id,
                    idempotency_key=idempotency_key,
                    call_id=call_id,
                    service_request_id=request_id,
                    provider_id=quote_row.provider_id,
                    category=quote.service.value,
                    status="CONFIRMED",
                    price=Decimal(str(quote.price)),
                    currency=quote.currency,
                    eta_minutes=quote.eta_minutes,
                    confirmation_method=confirmation.method,
                    confirmation_evidence=confirmation.evidence[:200],
                    simulated=quote.simulated,
                )
                session.add(booking)
                await session.flush()
                session.add(
                    m.BookingStatusHistory(
                        booking_id=booking.id, from_status="QUOTED", to_status="CONFIRMED", changed_by="agent"
                    )
                )
                session.add(
                    m.AuditLog(
                        actor="agent",
                        action="booking.created",
                        entity_type="booking",
                        entity_id=booking.reference,
                        details={"call_sid": state.call_sid, "quote": quote.quote_id, "method": confirmation.method},
                    )
                )
        except (IntegrityError, QuoteNotValidError) as exc:
            if isinstance(exc, QuoteNotValidError) and exc.reason != "accepted":
                raise
            # A concurrent request booked this quote first (it waited on the quote's row lock, or hit the
            # unique constraints): return that booking.
            existing = await self._by_idempotency_key(idempotency_key) or await self._by_quote(quote.quote_id)
            if existing is None or existing.call_sid != state.call_sid:
                raise
            return existing, False
        created = await self.get(booking.reference)
        assert created is not None  # noqa: S101 - just committed
        return created, True

    async def _by_idempotency_key(self, key: str) -> Booking | None:
        async with self._sessions() as session:
            ref = await session.scalar(select(m.Booking.reference).where(m.Booking.idempotency_key == key))
        return await self.get(ref)

    async def _by_quote(self, quote_code: str) -> Booking | None:
        async with self._sessions() as session:
            ref = await session.scalar(
                select(m.Booking.reference).join(m.ServiceQuote).where(m.ServiceQuote.code == quote_code)
            )
        return await self.get(ref)

    async def get(self, reference: str | None) -> Booking | None:
        if not reference:
            return None
        async with self._sessions() as session:
            row = await session.execute(
                select(m.Booking, m.Call.call_sid, m.ServiceQuote.code, m.Provider)
                .join(m.Call, m.Booking.call_id == m.Call.id)
                .join(m.ServiceQuote, m.Booking.quote_id == m.ServiceQuote.id)
                .join(m.Provider, m.Booking.provider_id == m.Provider.id)
                .where(m.Booking.reference == reference)
            )
            found = row.first()
        return _to_dto(*found) if found else None

    async def set_status(
        self, booking: Booking, status: str, *, actor: str = "agent", note: str | None = None
    ) -> Booking:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(m.Booking).where(m.Booking.reference == booking.reference).with_for_update()
            )
            if row is None:
                raise LookupError(booking.reference)
            if status not in TRANSITIONS[row.status]:
                raise InvalidTransitionError(f"{row.status} -> {status}")
            previous = row.status
            row.status = status
            row.status_changed_at = datetime.now(UTC)
            if status == "CANCELLED":
                row.cancelled_at = datetime.now(UTC)
                row.cancel_reason = note
            if previous in ACTIVE_STATUSES and status not in ACTIVE_STATUSES:
                # The job no longer occupies the provider.
                await session.execute(
                    update(m.Provider)
                    .where(m.Provider.id == row.provider_id, m.Provider.current_active_jobs > 0)
                    .values(current_active_jobs=m.Provider.current_active_jobs - 1)
                )
            session.add(
                m.BookingStatusHistory(
                    booking_id=row.id, from_status=previous, to_status=status, changed_by=actor, note=note
                )
            )
            session.add(
                m.AuditLog(
                    actor=actor,
                    action=f"booking.{status.lower()}",
                    entity_type="booking",
                    entity_id=row.reference,
                    details={"from": previous, "note": note},
                )
            )
        updated = await self.get(booking.reference)
        assert updated is not None  # noqa: S101
        return updated

    async def enable_sms_updates(self, reference: str) -> None:
        """The caller agreed to texts: later status changes of this booking are texted too."""
        async with self._sessions() as session, session.begin():
            await session.execute(update(m.Booking).where(m.Booking.reference == reference).values(sms_updates=True))

    async def get_for_caller(self, reference: str, caller_key: str | None) -> Booking | None:
        """The booking only if it was made from the same phone number (keyed hash), else None."""
        if not caller_key:
            return None
        async with self._sessions() as session:
            owner = await session.scalar(
                select(m.Call.caller_key)
                .join(m.Booking, m.Booking.call_id == m.Call.id)
                .where(m.Booking.reference == reference)
            )
        if owner is None or not secrets.compare_digest(owner, caller_key):
            return None
        return await self.get(reference)

    async def expire_quotes(self) -> int:
        """Mark open quotes past their expiry as EXPIRED; returns how many."""
        async with self._sessions() as session, session.begin():
            result = await session.execute(
                update(m.ServiceQuote)
                .where(m.ServiceQuote.status == "OPEN", m.ServiceQuote.expires_at < datetime.now(UTC))
                .values(status="EXPIRED")
            )
        return result.rowcount or 0
