"""Phase 8: booking revalidation, dispatch lifecycle, simulator, operator API, returning callers."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from google.genai import types
from sqlalchemy import delete, select, update

from app.agent.state import CallState
from app.database import models as m
from app.database.connection import Database
from app.services.bookings import (
    ACTIVE_STATUSES,
    InvalidTransitionError,
    PgBookingStore,
    ProviderUnavailableError,
    QuoteNotValidError,
)
from app.services.dispatch import DispatchService, DispatchSimulator
from app.tools.definitions import build_registry, normalise_reference
from app.tools.executor import ToolExecutor
from app.utils.privacy import caller_key
from tests.conftest import TEST_DATABASE_URL, make_settings
from tests.integration.test_health import services_up
from tests.integration.test_persistence import make_quote, provider_with_capacity, ready_state, yes
from tests.integration.test_voice_webhook import _redis_hash
from tests.twilio_helpers import CALLER_NUMBER, TEST_AUTH_TOKEN, new_call_sid, sign, voice_params
from tests.unit.test_tools import make_ctx

pytestmark = [pytest.mark.integration, services_up]

TOKEN = "operator-token-" + "x" * 32


@pytest.fixture
async def db():
    from app.database.repositories.providers import seed_providers
    from app.services.providers import generate_demo_providers

    database = Database(TEST_DATABASE_URL)
    await seed_providers(database.sessionmaker, generate_demo_providers(make_settings()))
    yield database
    await database.dispose()


async def booked(db: Database, *, caller: str | None = None) -> tuple[PgBookingStore, str, CallState]:
    store = PgBookingStore(db.sessionmaker)
    code = await provider_with_capacity(db, 3)
    state = ready_state(new_call_sid())
    state.caller_key = caller
    quote = make_quote(code)
    await store.save_quote(state, quote)
    booking, _ = await store.create(state, quote, yes(quote))
    return store, booking.reference, state


# --------------------------------------------------------------------------- revalidation


async def test_expired_superseded_and_foreign_quotes_are_refused(db: Database) -> None:
    store = PgBookingStore(db.sessionmaker)
    code = await provider_with_capacity(db, 3)
    state = ready_state(new_call_sid())

    expired = make_quote(code)
    await store.save_quote(state, expired)
    async with db.sessionmaker() as session, session.begin():
        await session.execute(
            update(m.ServiceQuote)
            .where(m.ServiceQuote.code == expired.quote_id)
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    with pytest.raises(QuoteNotValidError, match="expired"):
        await store.create(state, expired, yes(expired))

    first, second = make_quote(code), make_quote(code, quote_id="Q-" + format(time.time_ns() % 0xFFFFFFFF, "08X"))
    await store.save_quote(state, first)
    await store.save_quote(state, second)  # supersedes the first
    with pytest.raises(QuoteNotValidError, match="superseded"):
        await store.create(state, first, yes(first))

    other_call = ready_state(new_call_sid())
    with pytest.raises(QuoteNotValidError, match="other_call"):
        await store.create(other_call, second, yes(second))
    booking, created = await store.create(state, second, yes(second))
    assert created and booking.status == "CONFIRMED"


async def test_provider_that_stopped_offering_the_service_is_not_booked(db: Database) -> None:
    store = PgBookingStore(db.sessionmaker)
    code = await provider_with_capacity(db, 3)
    state = ready_state(new_call_sid())
    quote = make_quote(code)
    await store.save_quote(state, quote)
    async with db.sessionmaker() as session, session.begin():
        provider_id = await session.scalar(select(m.Provider.id).where(m.Provider.code == code))
        removed = await session.execute(
            delete(m.ProviderService)
            .where(m.ProviderService.provider_id == provider_id, m.ProviderService.category == "battery")
            .returning(m.ProviderService.category)
        )
        had_service = removed.first() is not None
    try:
        with pytest.raises(ProviderUnavailableError):
            await store.create(state, quote, yes(quote))
    finally:
        if had_service:
            async with db.sessionmaker() as session, session.begin():
                session.add(m.ProviderService(provider_id=provider_id, category="battery"))


# --------------------------------------------------------------------------- lifecycle


class Recorder:
    def __init__(self, fail: bool = False) -> None:
        self.seen: list[tuple[str, str, str]] = []
        self.fail = fail

    async def __call__(self, booking, previous: str) -> None:
        self.seen.append((booking.reference, previous, booking.status))
        if self.fail:
            raise RuntimeError("notification service down")


class Events:
    def __init__(self) -> None:
        self.published: list[tuple[str, dict]] = []

    async def publish(self, kind: str, **data) -> None:
        self.published.append((kind, data))


async def test_dispatch_lifecycle_history_events_and_listeners(db: Database) -> None:
    store, reference, _ = await booked(db)
    events, good, bad = Events(), Recorder(), Recorder(fail=True)
    dispatch = DispatchService(store, events, [bad, good])  # type: ignore[arg-type]
    for status in ("ASSIGNED", "EN_ROUTE", "ARRIVED", "IN_PROGRESS", "COMPLETED"):
        await dispatch.change_status(reference, status, actor="operator:test")
    with pytest.raises(InvalidTransitionError):
        await dispatch.change_status(reference, "CANCELLED", actor="operator:test")
    with pytest.raises(LookupError):
        await dispatch.change_status("RR-ZZZZZZ", "ASSIGNED", actor="operator:test")
    assert [s for _, _, s in good.seen] == ["ASSIGNED", "EN_ROUTE", "ARRIVED", "IN_PROGRESS", "COMPLETED"]
    assert len(bad.seen) == 5  # a failing listener did not stop the others or undo anything
    assert [(k, d["previous"], d["status"], d["actor"]) for k, d in events.published][-1] == (
        "booking.status",
        "IN_PROGRESS",
        "COMPLETED",
        "operator",
    )
    async with db.sessionmaker() as session:
        row = await session.scalar(select(m.Booking).where(m.Booking.reference == reference))
        history = (
            await session.scalars(
                select(m.BookingStatusHistory.to_status)
                .where(m.BookingStatusHistory.booking_id == row.id)
                .order_by(m.BookingStatusHistory.created_at)
            )
        ).all()
    assert history == ["CONFIRMED", "ASSIGNED", "EN_ROUTE", "ARRIVED", "IN_PROGRESS", "COMPLETED"]


async def test_simulator_moves_bookings_along_on_schedule(db: Database) -> None:
    from redis.asyncio import Redis

    from tests.conftest import TEST_REDIS_URL

    store, reference, _ = await booked(db)
    async with db.sessionmaker() as session, session.begin():  # only this booking is in flight
        await session.execute(
            update(m.Booking)
            .where(m.Booking.reference != reference, m.Booking.status.in_(ACTIVE_STATUSES))
            .values(status="COMPLETED")
        )
    settings = make_settings(dispatch_step_seconds=30, dispatch_time_scale=0.1)
    redis = Redis.from_url(TEST_REDIS_URL)
    simulator = DispatchSimulator(settings, db.sessionmaker, DispatchService(store), redis)
    try:
        assert await simulator.tick() == []  # nothing is due yet
        statuses = []
        for _ in range(5):
            later = datetime.now(UTC) + timedelta(hours=1)
            statuses += [s for ref, s in await simulator.tick(now=later) if ref == reference]
        assert statuses == ["ASSIGNED", "EN_ROUTE", "ARRIVED", "IN_PROGRESS", "COMPLETED"]
        assert await simulator._hold_lease()
        await simulator.aclose()
        assert await redis.get("rr:lock:dispatch-simulator") is None  # lease released on shutdown
    finally:
        await redis.aclose()


# --------------------------------------------------------------------------- operator API


def operator_client(**overrides) -> tuple[TestClient, object]:
    from app.main import create_app
    from tests.unit.test_location_matching import FakeRouter
    from tests.unit.test_tools import FakeGeocoder

    settings = make_settings(**{"dashboard_token": TOKEN, **overrides})
    app = create_app(settings, geocoder=FakeGeocoder(), router=FakeRouter())
    return TestClient(app), app


async def test_operator_api(db: Database) -> None:
    _, reference, _ = await booked(db)
    client, _ = operator_client()
    auth = {"Authorization": f"Bearer {TOKEN}"}
    with client:
        assert client.get("/api/bookings").status_code == 401
        assert client.get("/api/bookings", headers={"Authorization": "Bearer wrong"}).status_code == 401
        listed = client.get("/api/bookings", params={"limit": 200}, headers=auth).json()
        assert reference in {b["reference"] for b in listed["items"]}

        detail = client.get(f"/api/bookings/{reference}", headers=auth).json()
        assert detail["status"] == "CONFIRMED" and detail["allowed_next"] == ["ASSIGNED", "CANCELLED", "FAILED"]
        assert detail["history"][0]["to"] == "CONFIRMED" and detail["vehicle"] == {"make": "Honda", "model": "Civic"}
        assert detail["location"]["label"] == "Main St"

        assert client.get("/api/bookings/not-a-ref", headers=auth).status_code == 422
        assert client.get("/api/bookings/RR-ZZZZZZ", headers=auth).status_code == 404
        moved = client.post(f"/api/bookings/{reference}/status", json={"status": "ASSIGNED"}, headers=auth)
        assert moved.status_code == 200 and moved.json() == {
            "reference": reference,
            "previous": "CONFIRMED",
            "status": "ASSIGNED",
        }
        skip = client.post(f"/api/bookings/{reference}/status", json={"status": "COMPLETED"}, headers=auth)
        assert skip.status_code == 409
        no_reason = client.post(f"/api/bookings/{reference}/status", json={"status": "CANCELLED"}, headers=auth)
        assert no_reason.status_code == 422
        cancelled = client.post(
            f"/api/bookings/{reference}/status", json={"status": "CANCELLED", "note": "duplicate"}, headers=auth
        )
        assert cancelled.status_code == 200
        history = client.get(f"/api/bookings/{reference}", headers=auth).json()["history"]
        assert [(h["to"], h["by"]) for h in history][-1] == ("CANCELLED", "operator:dashboard")

    disabled, _ = operator_client(dashboard_token=None)
    with disabled:
        assert disabled.get("/api/bookings", headers=auth).status_code == 503


# --------------------------------------------------------------------------- returning callers


def test_reference_normalisation() -> None:
    assert normalise_reference("RR-7KQ2MX") == "RR-7KQ2MX"
    assert normalise_reference("r r 7 k q 2 m x") == "RR-7KQ2MX"
    assert normalise_reference("7kq2mx") == "RR-7KQ2MX"
    assert normalise_reference("RR-7KQ2M") is None
    assert normalise_reference("RR-7KQ2M0") is None  # 0 is never used in references


def test_webhook_stores_a_keyed_hash_of_the_caller_number() -> None:
    client, _ = operator_client(
        twilio_auth_token=TEST_AUTH_TOKEN,
        twilio_account_sid="AC" + "a" * 32,
        public_base_url="https://rescue.test.example",
        google_api_key="AIza" + "k" * 35,
    )
    call_sid = new_call_sid()
    params = voice_params(call_sid)
    with client:
        settings = client.app.state.settings  # type: ignore[attr-defined]
        response = client.post(
            "/voice/incoming", data=params, headers={"X-Twilio-Signature": sign(settings, "/voice/incoming", params)}
        )
        assert response.status_code == 200
    stored = _redis_hash(call_sid)
    assert stored["caller_key"] == caller_key(CALLER_NUMBER, TEST_AUTH_TOKEN.encode())
    assert CALLER_NUMBER.lstrip("+") not in str(stored)


async def test_returning_caller_can_check_and_cancel_only_their_own_booking(db: Database) -> None:
    owner = caller_key("+15557654321", b"secret")
    store, reference, _ = await booked(db, caller=owner)
    executor = ToolExecutor(build_registry())

    def new_call(key: str | None):
        ctx = make_ctx()
        ctx.services.bookings = store
        ctx.state = CallState(call_sid=new_call_sid(), caller_key=key)
        return ctx

    async def run(ctx, name: str, **args) -> dict:
        outcome = await executor.execute(
            types.FunctionCall(id=f"id-{name}-{time.time_ns()}", name=name, args=args), ctx
        )
        return outcome.response.response

    stranger = new_call(caller_key("+15550000000", b"secret"))
    for _ in range(3):
        assert (await run(stranger, "lookup_booking", reference=reference))["result"]["found"] is False
    assert (await run(stranger, "lookup_booking", reference=reference))["error"]["code"] == "too_many_attempts"
    assert (await run(stranger, "get_booking_status"))["error"]["code"] == "not_allowed_now"

    withheld = new_call(None)
    assert (await run(withheld, "lookup_booking", reference=reference))["result"]["reason"] == "caller_number_withheld"

    returning = new_call(owner)
    spoken = " ".join(reference.replace("-", ""))  # "R R 7 K ..."
    found = (await run(returning, "lookup_booking", reference=spoken))["result"]
    assert found["found"] and found["booking_reference"] == reference
    status = (await run(returning, "get_booking_status"))["result"]
    assert status["status"] == "CONFIRMED" and "provider" in status["status_meaning"]

    refused = (await run(returning, "cancel_booking"))["result"]
    assert refused["cancelled"] is False  # the caller has not asked to cancel
    returning.caller_input.add_speech("Please cancel my booking", at=time.time())
    cancelled = (await run(returning, "cancel_booking", reason="no longer needed"))["result"]
    assert cancelled == {"booking_reference": reference, "status": "CANCELLED"}
    assert (await store.get(reference)).status == "CANCELLED"  # type: ignore[union-attr]
