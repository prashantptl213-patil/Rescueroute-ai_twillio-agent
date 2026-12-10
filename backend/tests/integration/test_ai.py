"""AI features against the real database, with a scripted model in place of Claude or Gemini."""

from __future__ import annotations

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.ai.provider import AssistantTurn, ToolCall
from app.ai.review import review_call
from app.database import models as m
from app.database.connection import Database
from app.database.repositories.calls import archive_call
from tests.conftest import make_settings
from tests.integration.test_dispatch import TOKEN, booked, operator_client
from tests.integration.test_health import services_up
from tests.integration.test_persistence import ready_state
from tests.twilio_helpers import new_call_sid
from tests.unit.test_ai import ScriptedProvider

pytestmark = [pytest.mark.integration, services_up]


def ai_app(provider: ScriptedProvider) -> FastAPI:
    from app.main import create_app
    from tests.unit.test_location_matching import FakeRouter
    from tests.unit.test_tools import FakeGeocoder

    settings = make_settings(dashboard_token=TOKEN)
    return create_app(settings, geocoder=FakeGeocoder(), router=FakeRouter(), ai_provider=provider)


AUTH = {"Authorization": f"Bearer {TOKEN}"}

REVIEW = {
    "summary": "Caller with a flat tyre on Main St was booked after confirming the price.",
    "caller_need": "flat tyre",
    "outcome": "booked",
    "sentiment": "neutral",
    "sentiment_reason": "Calm throughout.",
    "quality_score": 82,
    "checks": {"asked_about_safety_first": "yes", "read_back_booking_reference": "no"},
    "issues": ["Did not read back the booking reference."],
    "follow_up": "",
}


async def archived_call(db: Database, *, caller_speaks: bool = True) -> str:
    call_sid = new_call_sid()
    now = time.time()
    transcript = [{"role": "agent", "text": "RescueRoute here. Are you somewhere safe?", "ts": now}]
    if caller_speaks:
        transcript.append({"role": "caller", "text": "Yes, I have a flat tyre on Main St.", "ts": now + 1})
    await archive_call(
        db.sessionmaker,
        call_sid=call_sid,
        lifecycle={"from_masked": "+1******4321", "status": "completed", "end_reason": "caller_hangup"},
        transcript=transcript,
        tool_log=[{"tool": "check_safety", "status": "ok", "duration_ms": 0.4, "stage": "issue", "ts": now}],
        state=ready_state(call_sid),
    )
    return call_sid


async def test_reviews_are_stored_and_shown(db: Database) -> None:
    call_sid = await archived_call(db)
    provider = ScriptedProvider(review=REVIEW)
    stored = await review_call(provider, db.sessionmaker, call_sid)
    assert stored is not None and stored["quality_score"] == 82 and stored["provider"] == "fake"
    assert stored["checks"]["explicit_consent_before_booking"] == "not_applicable"  # missing checks are filled in
    assert "<transcript>" in provider.prompt and "flat tyre" in provider.prompt

    # A second run reuses the stored review unless forced.
    again = ScriptedProvider(review={**REVIEW, "quality_score": 40})
    assert (await review_call(again, db.sessionmaker, call_sid))["quality_score"] == 82
    assert (await review_call(again, db.sessionmaker, call_sid, force=True))["quality_score"] == 40
    async with db.sessionmaker() as session:
        rows = (await session.scalars(select(m.CallReview).join(m.Call).where(m.Call.call_sid == call_sid))).all()
    assert len(rows) == 1

    silent = await archived_call(db, caller_speaks=False)
    assert await review_call(provider, db.sessionmaker, silent) is None
    assert await review_call(provider, db.sessionmaker, new_call_sid()) is None

    client, _ = operator_client()
    with client:
        detail = client.get(f"/api/calls/{call_sid}", headers=AUTH).json()
        assert detail["review"]["summary"].startswith("Caller with a flat tyre")
        reviews = client.get("/api/analytics", headers=AUTH).json()["reviews"]
        assert reviews["reviewed"] >= 1 and "neutral" in reviews["by_sentiment"]
        # Without a key there is no provider: the review and copilot endpoints explain what to set.
        rerun = client.post(f"/api/calls/{call_sid}/review", headers=AUTH)
        assert rerun.status_code == 503 and "ANTHROPIC_API_KEY" in rerun.json()["error"]["message"]
        assert client.post("/api/copilot/messages", json={"message": "hi"}, headers=AUTH).status_code == 503
        assert client.get("/api/ai/status", headers=AUTH).json()["provider"] is None


async def test_review_endpoint_reruns_with_a_provider(db: Database) -> None:
    call_sid = await archived_call(db)
    with TestClient(ai_app(ScriptedProvider(review=REVIEW))) as client:
        assert client.post(f"/api/calls/{call_sid}/review").status_code == 401
        done = client.post(f"/api/calls/{call_sid}/review", headers=AUTH)
        assert done.status_code == 200 and done.json()["outcome"] == "booked"
        assert client.post(f"/api/calls/{new_call_sid()}/review", headers=AUTH).status_code == 404


async def test_copilot_changes_a_booking_only_after_approval(db: Database) -> None:
    _, reference, _ = await booked(db)
    update = ToolCall(
        id="t2", name="update_booking_status", input={"reference": reference, "status": "ASSIGNED", "note": None}
    )
    provider = ScriptedProvider(
        [
            AssistantTurn(text="", tool_calls=[ToolCall(id="t1", name="get_booking", input={"reference": reference})]),
            AssistantTurn(text=f"{reference} is CONFIRMED; I'll assign it.", tool_calls=[update]),
            AssistantTurn(text=f"Done: {reference} is now ASSIGNED.", tool_calls=[]),
        ]
    )
    from fastapi.testclient import TestClient

    with TestClient(ai_app(provider)) as client:
        assert client.get("/api/ai/status", headers=AUTH).json()["provider"] == "fake"
        first = client.post("/api/copilot/messages", json={"message": f"Assign {reference}"}, headers=AUTH).json()
        conversation, pending = first["conversation_id"], first["pending_action"]
        assert [s["tool"] for s in first["steps"]] == ["get_booking", "update_booking_status"]
        assert pending["description"] == f"Change booking {reference} from CONFIRMED to ASSIGNED"
        # The tool result the model saw was the real booking.
        assert '"status": "CONFIRMED"' in provider.requests[1][-1]["results"][0][2]

        blocked = client.post(
            "/api/copilot/messages", json={"conversation_id": conversation, "message": "?"}, headers=AUTH
        )
        assert blocked.status_code == 409
        async with db.sessionmaker() as session:
            assert await session.scalar(select(m.Booking.status).where(m.Booking.reference == reference)) == "CONFIRMED"

        body = {"conversation_id": conversation, "approve": True}
        assert client.post("/api/copilot/actions/unknown-action-1", json=body, headers=AUTH).status_code == 404
        done = client.post(f"/api/copilot/actions/{pending['id']}", json=body, headers=AUTH).json()
        assert done["reply"] == f"Done: {reference} is now ASSIGNED." and done["pending_action"] is None

        assert client.delete(f"/api/copilot/conversations/{conversation}", headers=AUTH).status_code == 204

    async with db.sessionmaker() as session:
        assert await session.scalar(select(m.Booking.status).where(m.Booking.reference == reference)) == "ASSIGNED"
        actors = (await session.scalars(select(m.AuditLog.actor).where(m.AuditLog.entity_id == reference))).all()
    assert "copilot:dashboard" in actors
