"""Phase 6: PostgreSQL schema, bookings, concurrency, archiving; Redis rate limits, locks and events."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select, text, update

from app.agent.state import (
    CallState,
    Confirmation,
    ConfirmedLocation,
    Quote,
    SafetyStatus,
    ServiceCategory,
    Vehicle,
)
from app.database import models as m
from app.database.connection import Database
from app.database.repositories.calls import archive_call
from app.database.repositories.providers import load_providers, seed_providers
from app.events.publisher import EVENTS_CHANNEL, EVENTS_STREAM, EventPublisher
from app.memory.rate_limit import RateLimiter
from app.services.bookings import InvalidTransitionError, PgBookingStore, ProviderUnavailableError
from app.services.providers import generate_demo_providers
from tests.conftest import TEST_DATABASE_URL, TEST_REDIS_URL, make_settings
from tests.integration.test_health import services_up
from tests.twilio_helpers import new_call_sid

pytestmark = [pytest.mark.integration, services_up]

EXPECTED_TABLES = {
    "operators",
    "providers",
    "provider_services",
    "provider_availability",
    "calls",
    "call_transcripts",
    "service_requests",
    "service_quotes",
    "bookings",
    "booking_status_history",
    "tool_execution_logs",
    "notifications",
    "audit_logs",
}


@pytest.fixture
async def db():
    database = Database(TEST_DATABASE_URL)
    await seed_providers(database.sessionmaker, generate_demo_providers(make_settings()))
    yield database
    await database.dispose()


def ready_state(call_sid: str) -> CallState:
    return CallState(
        call_sid=call_sid,
        caller="+1******0000",
        safety=SafetyStatus.SAFE,
        service_category=ServiceCategory.BATTERY,
        issue_summary="battery dead",
        vehicle=Vehicle(make="Honda", model="Civic", plate="SECRET1"),
        location=ConfirmedLocation(label="Main St", latitude=42.1, longitude=-72.59, source="geocoded"),
    )


def make_quote(provider_code: str, quote_id: str | None = None, ttl: float = 300) -> Quote:
    now = time.time()
    return Quote(
        quote_id=quote_id or f"Q-{int(now * 1e6) % 0xFFFFFFFF:08X}",
        provider_id=provider_code,
        provider_name="Test (simulated)",
        service=ServiceCategory.BATTERY,
        price=95.0,
        currency="USD",
        eta_minutes=25,
        eta_source="estimate",
        created_at=now,
        expires_at=now + ttl,
    )


def yes(quote: Quote) -> Confirmation:
    return Confirmation(quote_id=quote.quote_id, method="voice", evidence="yes please", confirmed_at=time.time())


async def provider_with_capacity(db: Database, free: int) -> str:
    """A provider set up to have exactly ``free`` open slots."""
    async with db.sessionmaker() as session, session.begin():
        row = await session.scalar(
            select(m.Provider)
            .join(m.ProviderService)
            .where(m.Provider.is_available.is_(True), m.ProviderService.category == "battery")
            .order_by(m.Provider.code)
            .limit(1)
            .offset(7)
        )
        row.max_active_jobs = free
        row.current_active_jobs = 0
        return row.code


async def test_migration_created_every_table_with_constraints(db: Database) -> None:
    async with db.engine.connect() as conn:
        tables = set(
            (await conn.execute(text("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")))
            .scalars()
            .all()
        )
        assert EXPECTED_TABLES <= tables
        version = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
        assert version
    async with db.sessionmaker() as session:
        with pytest.raises(Exception, match="ck_providers_capacity"):
            await session.execute(update(m.Provider).values(current_active_jobs=m.Provider.max_active_jobs + 1))
            await session.commit()


async def test_provider_seed_is_idempotent_and_loads_back(db: Database) -> None:
    settings = make_settings()
    assert await seed_providers(db.sessionmaker, generate_demo_providers(settings)) == 0
    loaded = await load_providers(db.sessionmaker)
    assert len(loaded) >= settings.demo_provider_count
    assert all(p.services for p in loaded)


async def test_booking_survives_restart_and_records_history(db: Database) -> None:
    code = await provider_with_capacity(db, 2)
    state = ready_state(new_call_sid())
    quote = make_quote(code)
    store = PgBookingStore(db.sessionmaker)
    await store.save_quote(state, quote)
    booking, created = await store.create(state, quote, yes(quote))
    assert created and booking.status == "CONFIRMED"

    # "Restart": a brand-new engine and store see the same booking.
    fresh = Database(TEST_DATABASE_URL)
    try:
        again = await PgBookingStore(fresh.sessionmaker).get(booking.reference)
        assert again is not None and again.call_sid == state.call_sid and again.provider_id == code
        async with fresh.sessionmaker() as session:
            row = await session.scalar(select(m.Booking).where(m.Booking.reference == booking.reference))
            history = (
                await session.scalars(select(m.BookingStatusHistory).where(m.BookingStatusHistory.booking_id == row.id))
            ).all()
            assert [(h.from_status, h.to_status) for h in history] == [("QUOTED", "CONFIRMED")]
            request = await session.scalar(
                select(m.ServiceRequest).where(m.ServiceRequest.id == row.service_request_id)
            )
            assert request.vehicle == {"make": "Honda", "model": "Civic"}  # the plate is not stored
            quote_row = await session.scalar(select(m.ServiceQuote).where(m.ServiceQuote.code == quote.quote_id))
            assert quote_row.status == "ACCEPTED"
            audit = await session.scalar(
                select(func.count()).select_from(m.AuditLog).where(m.AuditLog.entity_id == booking.reference)
            )
            assert audit == 1
    finally:
        await fresh.dispose()


async def test_concurrent_duplicate_requests_create_one_booking(db: Database) -> None:
    code = await provider_with_capacity(db, 3)
    state = ready_state(new_call_sid())
    quote = make_quote(code)
    store = PgBookingStore(db.sessionmaker)
    results = await asyncio.gather(*(store.create(state, quote, yes(quote)) for _ in range(5)))
    references = {booking.reference for booking, _ in results}
    assert len(references) == 1
    assert sum(created for _, created in results) == 1
    async with db.sessionmaker() as session:
        jobs = await session.scalar(select(m.Provider.current_active_jobs).where(m.Provider.code == code))
    assert jobs == 1  # capacity taken once


async def test_last_slot_cannot_be_taken_twice(db: Database) -> None:
    code = await provider_with_capacity(db, 1)
    store = PgBookingStore(db.sessionmaker)
    states = [ready_state(new_call_sid()) for _ in range(2)]
    quotes = [make_quote(code, quote_id=f"Q-{(int(time.time() * 1000) + i) % 0xFFFFFFFF:08X}") for i in range(2)]
    outcomes = await asyncio.gather(
        *(store.create(s, q, yes(q)) for s, q in zip(states, quotes, strict=True)), return_exceptions=True
    )
    assert sum(isinstance(o, tuple) for o in outcomes) == 1
    assert sum(isinstance(o, ProviderUnavailableError) for o in outcomes) == 1


async def test_status_transitions_release_capacity(db: Database) -> None:
    code = await provider_with_capacity(db, 1)
    store = PgBookingStore(db.sessionmaker)
    state = ready_state(new_call_sid())
    quote = make_quote(code)
    booking, _ = await store.create(state, quote, yes(quote))
    with pytest.raises(InvalidTransitionError):
        await store.set_status(booking, "COMPLETED")  # must go through the dispatch steps
    cancelled = await store.set_status(booking, "CANCELLED", actor="operator:test", note="caller found help")
    assert cancelled.status == "CANCELLED"
    with pytest.raises(InvalidTransitionError):
        await store.set_status(cancelled, "CONFIRMED")
    async with db.sessionmaker() as session:
        jobs = await session.scalar(select(m.Provider.current_active_jobs).where(m.Provider.code == code))
        row = await session.scalar(select(m.Booking).where(m.Booking.reference == booking.reference))
    assert jobs == 0 and row.cancel_reason == "caller found help" and row.cancelled_at is not None


async def test_archive_call_is_idempotent(db: Database) -> None:
    call_sid = new_call_sid()
    lifecycle = {"from_masked": "+1******4321", "status": "completed", "end_reason": "caller_hangup", "m_turns": "3"}
    transcript = [
        {"role": "agent", "text": "Hello", "ts": time.time()},
        {"role": "caller", "text": "Hi", "ts": time.time()},
    ]
    tools = [{"tool": "check_safety", "status": "ok", "duration_ms": 0.3, "stage": "issue", "ts": time.time()}]
    state = ready_state(call_sid)
    for _ in range(2):
        await archive_call(
            db.sessionmaker, call_sid=call_sid, lifecycle=lifecycle, transcript=transcript, tool_log=tools, state=state
        )
    async with db.sessionmaker() as session:
        call = await session.scalar(select(m.Call).where(m.Call.call_sid == call_sid))
        lines = await session.scalar(
            select(func.count()).select_from(m.CallTranscript).where(m.CallTranscript.call_id == call.id)
        )
        logs = await session.scalar(
            select(func.count()).select_from(m.ToolExecutionLog).where(m.ToolExecutionLog.call_id == call.id)
        )
    assert (call.caller_masked, call.end_reason, call.metrics) == ("+1******4321", "caller_hangup", {"turns": "3"})
    assert lines == 2 and logs == 1


async def test_rate_limiter_and_events() -> None:
    redis = Redis.from_url(TEST_REDIS_URL, decode_responses=True)
    try:
        limiter = RateLimiter(redis, prefix=f"t{time.time_ns()}", limit=2, window_seconds=60, pepper=b"k")
        assert [await limiter.hit("+15550001111") for _ in range(3)] == [True, True, False]
        assert await limiter.hit("+15550002222")  # separate identity
        keys = [k async for k in redis.scan_iter("rr:rl:*")]
        assert not any("5550001111" in k for k in keys)  # numbers are never stored in clear text

        pubsub = redis.pubsub()
        await pubsub.subscribe(EVENTS_CHANNEL)
        await pubsub.get_message(timeout=1)  # subscription confirmation
        await EventPublisher(redis).publish("booking.created", reference="RR-TEST01")
        message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=2)
        assert json.loads(message["data"])["reference"] == "RR-TEST01"
        latest = await redis.xrevrange(EVENTS_STREAM, count=1)
        assert json.loads(latest[0][1]["event"])["type"] == "booking.created"
        await pubsub.aclose()
    finally:
        await redis.aclose()
