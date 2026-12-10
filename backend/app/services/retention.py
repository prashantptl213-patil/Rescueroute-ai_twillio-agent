"""Configurable data retention (``DATA_RETENTION_DAYS``).

After the retention period, personal and free-text data from a call is removed:

- the transcript (deleted)
- what the caller described: problem, vehicle, place names and directions (cleared);
  the breakdown position is kept only to about 1 km for coverage statistics
- the caller-number hash, so the call can no longer be linked to a returning caller
- consent evidence (the caller's own words), cancellation reasons and status notes
- handoff summaries in the audit log
- live dashboard events in Redis (which carry transcript lines)

What stays is what the dashboard's history and analytics need and holds nothing personal:
masked numbers, statuses, timings, prices, providers and tool timings.
``DATA_RETENTION_DAYS=0`` keeps everything (for local development only).
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy import Float, Numeric, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import models as m
from app.events.publisher import EVENTS_STREAM
from app.utils.logging import get_logger

log = get_logger("app.services.retention")

RUN_GUARD = "rr:lock:retention"  # one purge per hour across all replicas
RUN_EVERY_SECONDS = 3600
CHECK_EVERY_SECONDS = 600
COARSE_DECIMALS = 2  # ~1 km


def _coarse(column):  # type: ignore[no-untyped-def]
    # PostgreSQL rounds to n places only for numeric, not double precision.
    return func.round(column.cast(Numeric), COARSE_DECIMALS).cast(Float)


@dataclass
class RetentionService:
    sessionmaker: async_sessionmaker[AsyncSession]
    redis: Redis | None
    days: int

    async def purge(self, now: datetime | None = None) -> dict[str, int]:
        """Remove personal data older than the retention period. Returns rows affected per kind."""
        if self.days <= 0:
            return {}
        cutoff = (now or datetime.now(UTC)) - timedelta(days=self.days)
        old_calls = select(m.Call.id).where(m.Call.started_at < cutoff)
        counts: dict[str, int] = {}
        async with self.sessionmaker() as session, session.begin():

            async def run(name: str, statement) -> None:  # type: ignore[no-untyped-def]
                result = await session.execute(statement)
                counts[name] = int(result.rowcount or 0)  # type: ignore[attr-defined]

            await run("transcripts", delete(m.CallTranscript).where(m.CallTranscript.call_id.in_(old_calls)))
            # AI reviews summarise the transcript, so they go with it.
            await run("call_reviews", delete(m.CallReview).where(m.CallReview.call_id.in_(old_calls)))
            await run(
                "service_requests",
                update(m.ServiceRequest)
                .where(
                    m.ServiceRequest.call_id.in_(old_calls),
                    (m.ServiceRequest.issue_summary.is_not(None))
                    | (m.ServiceRequest.vehicle.is_not(None))
                    | (m.ServiceRequest.location_label.is_not(None))
                    | (m.ServiceRequest.location_details.is_not(None))
                    | (m.ServiceRequest.latitude != _coarse(m.ServiceRequest.latitude)),
                )
                .values(
                    issue_summary=None,
                    vehicle=None,
                    location_label=None,
                    location_details=None,
                    latitude=_coarse(m.ServiceRequest.latitude),
                    longitude=_coarse(m.ServiceRequest.longitude),
                ),
            )
            await run(
                "caller_keys",
                update(m.Call)
                .where(m.Call.started_at < cutoff, m.Call.caller_key.is_not(None))
                .values(caller_key=None),
            )
            await run(
                "bookings",
                update(m.Booking)
                .where(
                    m.Booking.call_id.in_(old_calls),
                    m.Booking.confirmation_evidence.is_not(None) | m.Booking.cancel_reason.is_not(None),
                )
                .values(confirmation_evidence=None, cancel_reason=None),
            )
            await run(
                "status_notes",
                update(m.BookingStatusHistory)
                .where(m.BookingStatusHistory.created_at < cutoff, m.BookingStatusHistory.note.is_not(None))
                .values(note=None),
            )
            await run(
                "handoff_summaries",
                update(m.AuditLog)
                .where(
                    m.AuditLog.action == "call.handoff",
                    m.AuditLog.created_at < cutoff,
                    m.AuditLog.details.is_not(None),
                )
                .values(details=None),
            )
        if self.redis is not None:
            try:
                counts["events"] = int(
                    await self.redis.xtrim(EVENTS_STREAM, minid=f"{int(cutoff.timestamp() * 1000)}-0")
                )
            except Exception as exc:  # noqa: BLE001 - the stream is capped anyway
                log.warning("retention.events_trim_failed", error_type=type(exc).__name__)
        log.info("retention.purged", days=self.days, **counts)
        return counts


@dataclass
class RetentionTask:
    """Runs the purge about once an hour, on one replica at a time."""

    service: RetentionService
    redis: Redis
    _task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="data_retention")

    async def aclose(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        while True:
            try:
                if await self.redis.set(RUN_GUARD, "1", nx=True, ex=RUN_EVERY_SECONDS):
                    await self.service.purge()
            except Exception as exc:  # noqa: BLE001 - try again at the next check
                log.warning("retention.purge_failed", error_type=type(exc).__name__)
            await asyncio.sleep(CHECK_EVERY_SECONDS)
