"""Dispatch: moving bookings through their lifecycle and telling everyone about it.

Every status change goes through ``DispatchService.change_status``:

* The transition is validated (``TRANSITIONS``) and written in one transaction,
  together with a history row and an audit entry. Leaving an active status
  frees the provider's slot.
* A ``booking.status`` event is published for the dashboard.
* Registered listeners run afterwards. Phase 9 sends SMS updates this way.
  A failing listener never undoes the change.

``DispatchSimulator`` plays the part of the simulated providers. Only one
backend replica runs it at a time, holding a Redis lease. It moves each
simulated booking along CONFIRMED → ASSIGNED → EN_ROUTE → ARRIVED →
IN_PROGRESS → COMPLETED. The driving time is the quoted ETA multiplied by
``DISPATCH_TIME_SCALE``. The simulator also marks open quotes past their
expiry as EXPIRED.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.database import models as m
from app.events.publisher import EventPublisher
from app.services.bookings import Booking, PgBookingStore
from app.utils.logging import get_logger

log = get_logger("app.services.dispatch")

StatusListener = Callable[[Booking, str], Awaitable[None]]  # (booking after the change, previous status)

# The simulated provider's next step from each status.
NEXT_STEP = {
    "CONFIRMED": "ASSIGNED",
    "ASSIGNED": "EN_ROUTE",
    "EN_ROUTE": "ARRIVED",
    "ARRIVED": "IN_PROGRESS",
    "IN_PROGRESS": "COMPLETED",
}
SIMULATOR_LEASE = "rr:lock:dispatch-simulator"
TICK_SECONDS = 5.0


@dataclass
class DispatchService:
    store: PgBookingStore
    events: EventPublisher | None = None
    listeners: list[StatusListener] = field(default_factory=list)

    async def change_status(
        self, reference: str, status: str, *, actor: str, note: str | None = None
    ) -> tuple[Booking, str]:
        """Apply one transition; returns (updated booking, previous status). Raises LookupError or
        InvalidTransitionError."""
        current = await self.store.get(reference)
        if current is None:
            raise LookupError(reference)
        previous = current.status
        updated = await self.store.set_status(current, status, actor=actor, note=note)
        log.info("booking.status_changed", reference=reference, previous=previous, status=status, actor=actor)
        if self.events is not None:
            await self.events.publish(
                "booking.status",
                reference=reference,
                call_sid=updated.call_sid,
                previous=previous,
                status=status,
                actor=actor.split(":", 1)[0],  # "operator:<id>" → "operator"
            )
        for listener in self.listeners:
            try:
                await listener(updated, previous)
            except Exception as exc:  # noqa: BLE001 - notifications must not undo a status change
                log.warning("booking.listener_failed", reference=reference, error_type=type(exc).__name__)
        return updated, previous


# --------------------------------------------------------------------------- read models for the operator API


async def list_bookings(
    sessionmaker: async_sessionmaker[AsyncSession], *, status: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    async with sessionmaker() as session:
        query = (
            select(m.Booking, m.Provider.code, m.Provider.name, m.Call.call_sid, m.Call.caller_masked)
            .join(m.Provider, m.Booking.provider_id == m.Provider.id)
            .join(m.Call, m.Booking.call_id == m.Call.id)
            .order_by(m.Booking.created_at.desc())
            .limit(limit)
        )
        if status:
            query = query.where(m.Booking.status == status)
        rows = (await session.execute(query)).all()
    return [_booking_view(b, code, name, call_sid, caller) for b, code, name, call_sid, caller in rows]


async def booking_detail(sessionmaker: async_sessionmaker[AsyncSession], reference: str) -> dict[str, Any] | None:
    async with sessionmaker() as session:
        row = (
            await session.execute(
                select(m.Booking, m.Provider.code, m.Provider.name, m.Call.call_sid, m.Call.caller_masked)
                .join(m.Provider, m.Booking.provider_id == m.Provider.id)
                .join(m.Call, m.Booking.call_id == m.Call.id)
                .where(m.Booking.reference == reference)
            )
        ).first()
        if row is None:
            return None
        booking = row[0]
        request = await session.get(m.ServiceRequest, booking.service_request_id)
        history = (
            await session.scalars(
                select(m.BookingStatusHistory)
                .where(m.BookingStatusHistory.booking_id == booking.id)
                .order_by(m.BookingStatusHistory.created_at)
            )
        ).all()
    view = _booking_view(*row)
    view["location"] = (
        {
            "label": request.location_label,
            "latitude": request.latitude,
            "longitude": request.longitude,
            "source": request.location_source,
            "details": request.location_details,
        }
        if request
        else None
    )
    view["issue_summary"] = request.issue_summary if request else None
    view["vehicle"] = request.vehicle if request else None
    view["confirmation"] = {"method": booking.confirmation_method, "evidence": booking.confirmation_evidence}
    view["history"] = [
        {
            "from": h.from_status,
            "to": h.to_status,
            "by": h.changed_by,
            "note": h.note,
            "at": h.created_at.isoformat(),
        }
        for h in history
    ]
    return view


def _booking_view(b: m.Booking, provider_code: str, provider_name: str, call_sid: str, caller: str) -> dict[str, Any]:
    return {
        "reference": b.reference,
        "status": b.status,
        "service": b.category,
        "provider_id": provider_code,
        "provider_name": provider_name,
        "price": float(b.price),
        "currency": b.currency,
        "eta_minutes": b.eta_minutes,
        "call_sid": call_sid,
        "caller": caller,
        "simulated": b.simulated,
        "created_at": b.created_at.isoformat(),
        "status_changed_at": b.status_changed_at.isoformat() if b.status_changed_at else None,
        "cancel_reason": b.cancel_reason,
    }


# --------------------------------------------------------------------------- simulated providers


def step_delay(status: str, eta_minutes: int, settings: Settings) -> float:
    """Seconds a simulated provider stays in ``status`` before the next step."""
    if status == "EN_ROUTE":
        return max(5.0, eta_minutes * 60 * settings.dispatch_time_scale)
    return float(settings.dispatch_step_seconds)


@dataclass
class DispatchSimulator:
    settings: Settings
    sessionmaker: async_sessionmaker[AsyncSession]
    dispatch: DispatchService
    redis: Redis
    _task: asyncio.Task[None] | None = None
    _owner: str = field(default_factory=lambda: secrets.token_hex(8))

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="dispatch_simulator")

    async def aclose(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        with contextlib.suppress(Exception):
            if await self.redis.get(SIMULATOR_LEASE) in (self._owner, self._owner.encode()):
                await self.redis.delete(SIMULATOR_LEASE)

    async def _run(self) -> None:
        while True:
            try:
                if await self._hold_lease():
                    await self.tick()
            except Exception as exc:  # noqa: BLE001 - keep simulating after a database or Redis hiccup
                log.warning("dispatch.simulator_tick_failed", error_type=type(exc).__name__)
            await asyncio.sleep(TICK_SECONDS)

    async def _hold_lease(self) -> bool:
        ttl = int(TICK_SECONDS * 3)
        if await self.redis.set(SIMULATOR_LEASE, self._owner, nx=True, ex=ttl):
            return True
        holder = await self.redis.get(SIMULATOR_LEASE)
        if holder in (self._owner, self._owner.encode()):
            await self.redis.expire(SIMULATOR_LEASE, ttl)
            return True
        return False

    async def tick(self, now: datetime | None = None) -> list[tuple[str, str]]:
        """Advance every simulated booking whose current step is over. Returns (reference, new status)."""
        now = now or datetime.now(UTC)
        await self.dispatch.store.expire_quotes()
        async with self.sessionmaker() as session:
            rows = (
                await session.execute(
                    select(m.Booking.reference, m.Booking.status, m.Booking.eta_minutes, m.Booking.status_changed_at)
                    .where(m.Booking.simulated.is_(True), m.Booking.status.in_(tuple(NEXT_STEP)))
                    .order_by(m.Booking.status_changed_at)
                    .limit(100)
                )
            ).all()
        advanced = []
        for reference, status, eta, changed_at in rows:
            if now - changed_at < timedelta(seconds=step_delay(status, eta, self.settings)):
                continue
            try:
                await self.dispatch.change_status(reference, NEXT_STEP[status], actor="simulator")
                advanced.append((reference, NEXT_STEP[status]))
            except Exception as exc:  # noqa: BLE001 - e.g. an operator changed it at the same moment
                log.info("dispatch.simulator_skip", reference=reference, error_type=type(exc).__name__)
        return advanced
