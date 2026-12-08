"""Phase 10: operator dashboard read models and the live event stream."""

from __future__ import annotations

import json
import threading
import time

import pytest

from app.database.connection import Database
from app.events.publisher import EVENTS_STREAM, EventPublisher
from app.services.notifications import NotificationService
from tests.integration.test_dispatch import TOKEN, booked, operator_client
from tests.integration.test_health import services_up
from tests.integration.test_notifications import FakeSms
from tests.twilio_helpers import CALLER_NUMBER

pytestmark = [pytest.mark.integration, services_up]
AUTH = {"Authorization": f"Bearer {TOKEN}"}


async def test_dashboard_endpoints_require_the_operator_token(db: Database) -> None:
    client, _ = operator_client()
    with client:
        for path in ("/api/calls", "/api/notifications", "/api/handoffs", "/api/events", f"/api/calls/CA{'0' * 32}"):
            assert client.get(path).status_code == 401, path
            assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401, path


async def test_calls_notifications_and_handoffs(db: Database) -> None:
    _, reference, state = await booked(db)
    await NotificationService(db.sessionmaker, FakeSms()).send(
        kind="booking_confirmation",
        call_sid=state.call_sid,
        body="x",
        idempotency_key=f"dash:{reference}",
        booking_reference=reference,
    )
    client, _ = operator_client()
    with client:
        calls = client.get("/api/calls", params={"limit": 200}, headers=AUTH).json()["items"]
        [call] = [c for c in calls if c["call_sid"] == state.call_sid]
        assert call["active"] is False and CALLER_NUMBER not in json.dumps(calls)

        detail = client.get(f"/api/calls/{state.call_sid}", headers=AUTH)
        assert detail.status_code == 200 and isinstance(detail.json()["transcript"], list)
        assert client.get(f"/api/calls/CA{'f' * 32}", headers=AUTH).status_code == 404
        assert client.get("/api/calls/not-a-sid", headers=AUTH).status_code == 422

        sent = client.get("/api/notifications", params={"limit": 200}, headers=AUTH).json()["items"]
        [row] = [n for n in sent if n["booking_reference"] == reference]
        assert row["status"] == "queued" and row["recipient"].startswith("+1***")
        assert client.get("/api/handoffs", headers=AUTH).json()["count"] >= 0


async def test_event_stream_catches_up_from_last_event_id(db: Database) -> None:
    client, app = operator_client()
    with client:
        redis = app.state.redis
        events = EventPublisher(redis)

        async def publish_two() -> str:
            cursor = (await redis.xrevrange(EVENTS_STREAM, count=1) or [("0-0", {})])[0][0]
            await events.publish("booking.status", reference="RR-DASH01", status="ASSIGNED")
            await events.publish("booking.status", reference="RR-DASH01", status="EN_ROUTE")
            return cursor

        cursor = client.portal.call(publish_two)
        with client.stream("GET", "/api/events", headers={**AUTH, "Last-Event-ID": cursor}) as response:
            assert response.headers["content-type"].startswith("text/event-stream")
            text = ""
            for chunk in response.iter_text():
                text += chunk
                if text.count("data: ") >= 2:
                    break
        blocks = [b for b in text.split("\n\n") if b.startswith("id: ")]
        statuses = [json.loads(b.split("data: ", 1)[1])["status"] for b in blocks[:2]]
        assert statuses == ["ASSIGNED", "EN_ROUTE"]


async def test_event_stream_survives_idle_periods_longer_than_the_redis_timeout(db: Database) -> None:
    """Regression: a 15 s blocking XREAD on a client with a 3 s socket timeout dropped the stream every 3 s."""
    client, app = operator_client()
    with client:
        events = EventPublisher(app.state.redis)

        def publish_later() -> None:
            time.sleep(4.5)  # longer than the shared Redis client's 3 s socket timeout
            client.portal.call(lambda: events.publish("booking.status", reference="RR-IDLE01", status="ARRIVED"))

        with client.stream("GET", "/api/events", headers=AUTH) as response:
            threading.Thread(target=publish_later, daemon=True).start()
            text = ""
            for chunk in response.iter_text():
                text += chunk
                if "data: " in text:
                    break
        assert text.startswith("retry: ") and "RR-IDLE01" in text


def test_cors_allows_the_catch_up_header() -> None:
    client, _ = operator_client(frontend_origin="http://localhost:3000")
    with client:
        response = client.options(
            "/api/events",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization,last-event-id",
            },
        )
    assert response.status_code == 200
    assert "last-event-id" in response.headers["access-control-allow-headers"].lower()


async def test_providers_analytics_and_map(db: Database) -> None:
    _, reference, state = await booked(db)
    client, _ = operator_client()
    with client:
        for path in ("/api/providers", "/api/analytics", "/api/map"):
            assert client.get(path).status_code == 401, path
        providers = client.get("/api/providers", headers=AUTH).json()
        assert providers["count"] >= 100 and all(p["simulated"] for p in providers["items"])
        assert all(0 <= p["active_jobs"] <= p["max_jobs"] for p in providers["items"])

        stats = client.get("/api/analytics", headers=AUTH).json()
        assert stats["bookings"]["total"] >= 1 and stats["bookings"]["by_status"]["CONFIRMED"] >= 1
        assert stats["bookings"]["average_eta_minutes"] > 0 and stats["calls"]["total"] >= 1
        assert 0 <= stats["providers"]["available"] <= stats["providers"]["total"]
        assert set(stats["voice"]) >= {"calls_measured", "response_latency_median_ms", "interruptions_per_call"}
        assert all({"tool", "calls", "failures", "average_ms"} <= set(t) for t in stats["tools"])

        jobs = client.get("/api/map", headers=AUTH).json()["jobs"]
        [job] = [j for j in jobs if j["reference"] == reference]
        assert job["status"] == "CONFIRMED" and job["provider"]["latitude"] is not None
        breakdown = job["breakdown"]
        assert breakdown is not None
        assert breakdown["latitude"] == round(state.location.latitude, 3)  # type: ignore[union-attr]


async def test_final_call_status_is_stored_and_archived_calls_are_not_active(db: Database) -> None:
    from datetime import UTC, datetime

    from sqlalchemy import select, update

    from app.database import models as m
    from tests.twilio_helpers import TEST_ACCOUNT_SID, TEST_AUTH_TOKEN, TEST_PUBLIC_URL, sign, status_params

    _, _, state = await booked(db)
    sid = state.call_sid
    client, app = operator_client(
        twilio_auth_token=TEST_AUTH_TOKEN, twilio_account_sid=TEST_ACCOUNT_SID, public_base_url=TEST_PUBLIC_URL
    )
    settings = app.state.settings

    def post_status(value: str) -> int:
        params = status_params(sid, value)
        headers = {"X-Twilio-Signature": sign(settings, "/voice/status", params)}
        return client.post("/voice/status", data=params, headers=headers).status_code

    def listed() -> dict:
        items = client.get("/api/calls", params={"limit": 200}, headers=AUTH).json()["items"]
        return next(c for c in items if c["call_sid"] == sid)

    with client:
        assert post_status("in-progress") == 204
        assert listed()["active"] is True
        async with db.sessionmaker() as session, session.begin():  # what the archive does when the stream ends
            await session.execute(update(m.Call).where(m.Call.call_sid == sid).values(ended_at=datetime.now(UTC)))
        assert listed()["active"] is False

        cursor = client.portal.call(lambda: app.state.redis.xrevrange(EVENTS_STREAM, count=1))
        assert post_status("completed") == 204
        latest = client.portal.call(lambda: app.state.redis.xrevrange(EVENTS_STREAM, count=1))
    assert latest != cursor and json.loads(latest[0][1]["event"])["type"] == "call.status"
    async with db.sessionmaker() as session:
        assert await session.scalar(select(m.Call.status).where(m.Call.call_sid == sid)) == "completed"
