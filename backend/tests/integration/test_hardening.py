"""Phase 11: security headers, operator throttling, daily cost budgets, data retention, slow queries."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from redis.asyncio import Redis
from sqlalchemy import select, text, update
from structlog.testing import capture_logs

from app.database import models as m
from app.database.connection import Database
from app.events.publisher import EVENTS_STREAM
from app.services.notifications import NotificationService
from app.services.retention import RetentionService
from tests.conftest import TEST_DATABASE_URL, TEST_REDIS_URL
from tests.integration.test_dispatch import TOKEN, booked, operator_client
from tests.integration.test_health import services_up
from tests.integration.test_notifications import FakeSms
from tests.integration.test_voice_webhook import _client, _post
from tests.twilio_helpers import new_call_sid, voice_params

pytestmark = [pytest.mark.integration, services_up]
AUTH = {"Authorization": f"Bearer {TOKEN}"}


async def clear(pattern: str) -> None:
    redis = Redis.from_url(TEST_REDIS_URL)
    try:
        keys = [key async for key in redis.scan_iter(pattern)]
        if keys:
            await redis.delete(*keys)
    finally:
        await redis.aclose()


# --------------------------------------------------------------------------- HTTP security headers


def test_security_headers() -> None:
    client, _ = operator_client(public_base_url="https://rescue.test.example")
    with client:
        live = client.get("/health/live")
        api = client.get("/api/bookings", headers=AUTH)
        page = client.get("/l/" + "x" * 32)  # the GPS page keeps its own, stricter policy
    for response in (live, api):
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert response.headers["strict-transport-security"].startswith("max-age=")
        assert response.headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert api.headers["cache-control"] == "no-store" and "cache-control" not in live.headers
    assert page.headers["content-security-policy"] != live.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"

    plain, _ = operator_client(public_base_url="http://localhost:8000")
    with plain:
        assert "strict-transport-security" not in plain.get("/health/live").headers


# --------------------------------------------------------------------------- operator throttling


async def test_repeated_wrong_operator_tokens_are_throttled() -> None:
    await clear("rr:rl:operator-auth:*")
    client, _ = operator_client(operator_auth_failure_limit=3)
    try:
        with client:
            assert client.get("/api/bookings", headers=AUTH).status_code == 200  # successes are not counted
            wrong = {"Authorization": "Bearer " + "w" * 40}
            assert [client.get("/api/bookings", headers=wrong).status_code for _ in range(3)] == [401] * 3
            blocked = client.get("/api/bookings", headers=wrong)
            assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0
            assert client.get("/api/bookings").status_code == 429  # a missing token counts as wrong
            # The real operator is never locked out (clients behind one proxy share an address).
            assert client.get("/api/bookings", headers=AUTH).status_code == 200
    finally:
        await clear("rr:rl:operator-auth:*")


# --------------------------------------------------------------------------- daily cost budgets


async def test_daily_call_budget() -> None:
    await clear("rr:budget:calls:*")
    client, settings = _client(google_api_key="AIza" + "k" * 35, max_calls_per_day=2)
    try:
        with client:
            answers = [_post(client, settings, "/voice/incoming", voice_params(new_call_sid())).text for _ in range(3)]
        assert ["<Connect>" in a for a in answers] == [True, True, False]
        assert "<Hangup" in answers[2]
    finally:
        await clear("rr:budget:calls:*")


async def test_daily_sms_budget_and_redis_failure(db: Database) -> None:
    await clear("rr:budget:sms:*")
    _, reference, state = await booked(db)
    redis = Redis.from_url(TEST_REDIS_URL)
    sms = FakeSms()
    try:
        service = NotificationService(db.sessionmaker, sms, redis=redis, daily_limit=1)

        async def send(svc: NotificationService, key: str):  # type: ignore[no-untyped-def]
            return await svc.send(kind="status_update", call_sid=state.call_sid, body="x", idempotency_key=key)

        first = await send(service, f"b1:{reference}")
        second = await send(service, f"b2:{reference}")
        assert (first.status, second.status, second.error) == ("queued", "failed", "daily_limit")
        assert len(sms.sent) == 1

        broken = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.5)
        closed = NotificationService(db.sessionmaker, sms, redis=broken, daily_limit=10)
        result = await send(closed, f"b3:{reference}")
        assert result.error == "daily_limit" and len(sms.sent) == 1  # fails closed: texts cost money
        await broken.aclose()
    finally:
        await redis.aclose()
        await clear("rr:budget:sms:*")


# --------------------------------------------------------------------------- data retention


async def test_retention_removes_personal_data_from_old_calls_only(db: Database) -> None:
    store, old_reference, old_state = await booked(db, caller="k" * 64)
    _, new_reference, new_state = await booked(db, caller="n" * 64)
    long_ago = datetime.now(UTC) - timedelta(days=45)
    async with db.sessionmaker() as session, session.begin():
        old_call = await session.scalar(select(m.Call).where(m.Call.call_sid == old_state.call_sid))
        new_call = await session.scalar(select(m.Call).where(m.Call.call_sid == new_state.call_sid))
        assert old_call is not None and new_call is not None
        old_call.started_at = long_ago
        for call in (old_call, new_call):
            session.add(m.CallTranscript(call_id=call.id, seq=0, role="caller", text="my plate is ABC123"))
            session.add(
                m.CallReview(
                    call_id=call.id, provider="fake", model="fake-model", summary="Red Ford, exit 5", outcome="booked",
                    sentiment="neutral", quality_score=80, details={},
                )
            )  # fmt: skip
        await session.execute(
            update(m.ServiceRequest)
            .where(m.ServiceRequest.call_id == old_call.id)
            .values(latitude=42.123456, longitude=-72.654321, location_details="behind the blue barn")
        )
        session.add(
            m.AuditLog(
                actor="agent", action="call.handoff", entity_type="call", entity_id=old_state.call_sid,
                details={"summary": "red Ford, I-91 exit 5"}, created_at=long_ago,
            )
        )  # fmt: skip
    redis = Redis.from_url(TEST_REDIS_URL, decode_responses=True)
    try:
        counts = await RetentionService(db.sessionmaker, redis, days=30).purge()
    finally:
        await redis.aclose()
    assert counts["transcripts"] >= 1 and counts["service_requests"] >= 1 and counts["handoff_summaries"] >= 1
    assert counts["call_reviews"] >= 1

    async with db.sessionmaker() as session:

        async def call_row(sid: str) -> m.Call:
            row = await session.scalar(select(m.Call).where(m.Call.call_sid == sid))
            assert row is not None
            return row

        old, new = await call_row(old_state.call_sid), await call_row(new_state.call_sid)
        transcripts = {
            call_id: n
            for call_id, n in (
                await session.execute(
                    text("select call_id, count(*) from call_transcripts where call_id in (:a, :b) group by call_id"),
                    {"a": old.id, "b": new.id},
                )
            ).all()
        }
        assert transcripts == {new.id: 1}
        reviewed = set(
            (
                await session.scalars(select(m.CallReview.call_id).where(m.CallReview.call_id.in_([old.id, new.id])))
            ).all()
        )
        assert reviewed == {new.id}
        assert old.caller_key is None and new.caller_key == "n" * 64
        request = await session.scalar(select(m.ServiceRequest).where(m.ServiceRequest.call_id == old.id))
        assert request is not None
        assert (request.issue_summary, request.vehicle, request.location_label, request.location_details) == (
            None, None, None, None,
        )  # fmt: skip
        assert (request.latitude, request.longitude) == (42.12, -72.65)
        recent = await session.scalar(select(m.ServiceRequest).where(m.ServiceRequest.call_id == new.id))
        assert recent is not None and recent.location_label is not None
        booking = await session.scalar(select(m.Booking).where(m.Booking.reference == old_reference))
        assert booking is not None and booking.confirmation_evidence is None and booking.status == "CONFIRMED"
        kept = await session.scalar(select(m.Booking).where(m.Booking.reference == new_reference))
        assert kept is not None and kept.confirmation_evidence is not None
        audit = await session.scalar(
            select(m.AuditLog).where(m.AuditLog.entity_id == old_state.call_sid, m.AuditLog.action == "call.handoff")
        )
        assert audit is not None and audit.details is None
    assert (await store.get(old_reference)) is not None  # bookings stay for history and analytics


async def test_retention_trims_old_dashboard_events_and_zero_keeps_everything(db: Database) -> None:
    redis = Redis.from_url(TEST_REDIS_URL, decode_responses=True)
    try:
        event_id = await redis.xadd(EVENTS_STREAM, {"event": "{}"})
        assert await RetentionService(db.sessionmaker, redis, days=0).purge() == {}
        assert await redis.xrange(EVENTS_STREAM, min=event_id, max=event_id)
        # Stream IDs only grow, so instead of a backdated event, look from 31 days ahead.
        later = datetime.now(UTC) + timedelta(days=31)
        counts = await RetentionService(db.sessionmaker, redis, days=30).purge(now=later)
        assert counts["events"] >= 1 and not await redis.xrange(EVENTS_STREAM, min=event_id, max=event_id)
    finally:
        await redis.aclose()


# --------------------------------------------------------------------------- observability


async def test_slow_queries_are_logged_without_parameters() -> None:
    database = Database(TEST_DATABASE_URL, slow_query_ms=5)
    try:
        with capture_logs() as logs:
            async with database.sessionmaker() as session:
                await session.execute(text("select pg_sleep(0.02), :secret"), {"secret": "ABC123"})
    finally:
        await database.dispose()
    [slow] = [entry for entry in logs if entry["event"] == "db.slow_query"]
    assert slow["duration_ms"] >= 5 and "pg_sleep" in slow["statement"] and "ABC123" not in str(slow)
