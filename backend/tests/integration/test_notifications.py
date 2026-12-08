"""Phase 9: SMS notification log, idempotency, delivery callbacks, status texts; human handoff."""

from __future__ import annotations

import secrets
import time
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from google.genai import types
from sqlalchemy import select

from app.agent.state import CallState, SafetyStatus, ServiceCategory, Vehicle
from app.database import models as m
from app.database.connection import Database
from app.services.dispatch import DispatchService
from app.services.notifications import NotificationService, confirmation_text
from app.services.sms import SentMessage, SmsError
from app.tools.definitions import build_registry
from app.tools.executor import ToolExecutor
from app.voice.handoff import handoff_summary
from app.voice.twiml import handoff_twiml
from tests.conftest import TEST_DATABASE_URL, make_settings
from tests.integration.test_dispatch import booked
from tests.integration.test_health import services_up
from tests.twilio_helpers import TEST_ACCOUNT_SID, TEST_AUTH_TOKEN, TEST_PUBLIC_URL, sign
from tests.unit.test_tools import make_ctx

pytestmark = [pytest.mark.integration, services_up]


class FakeSms:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail = fail

    async def send_to_caller(self, call_sid: str, body: str) -> SentMessage:
        if self.fail:
            raise SmsError("21610")
        self.sent.append((call_sid, body))
        return SentMessage(sid="SM" + secrets.token_hex(16), status="queued")


async def rows(db: Database, key: str) -> list[m.Notification]:
    async with db.sessionmaker() as session:
        return list((await session.scalars(select(m.Notification).where(m.Notification.idempotency_key == key))).all())


async def test_send_is_logged_idempotent_and_tracks_delivery(db: Database) -> None:
    _, reference, state = await booked(db)
    sms = FakeSms()
    service = NotificationService(db.sessionmaker, sms)
    key = f"sms:test:{reference}"
    first = await service.send(
        kind="booking_confirmation",
        call_sid=state.call_sid,
        body="hi",
        idempotency_key=key,
        booking_reference=reference,
    )
    again = await service.send(
        kind="booking_confirmation",
        call_sid=state.call_sid,
        body="hi",
        idempotency_key=key,
        booking_reference=reference,
    )
    assert (first.status, first.duplicate, again.duplicate, again.message_sid) == (
        "queued",
        False,
        True,
        first.message_sid,
    )
    assert len(sms.sent) == 1  # never texted twice
    [row] = await rows(db, key)
    assert row.to_masked == "+1******0000" and row.booking_id is not None and row.status == "queued"

    assert await service.record_status(first.message_sid, "delivered")
    assert not await service.record_status(first.message_sid, "sent")  # late callback cannot go backwards
    assert not await service.record_status("SM" + "f" * 32, "delivered")  # unknown message
    [row] = await rows(db, key)
    assert row.status == "delivered"


async def test_failures_are_recorded_and_do_not_touch_the_booking(db: Database) -> None:
    store, reference, state = await booked(db)
    failing = NotificationService(db.sessionmaker, FakeSms(fail=True))
    result = await failing.send(
        kind="status_update", call_sid=state.call_sid, body="x", idempotency_key=f"f:{reference}"
    )
    assert (result.status, result.error) == ("failed", "21610")
    [row] = await rows(db, f"f:{reference}")
    assert (row.status, row.error_code) == ("failed", "21610")
    disabled = NotificationService(db.sessionmaker, None)
    off = await disabled.send(kind="status_update", call_sid=state.call_sid, body="x", idempotency_key=f"d:{reference}")
    assert (off.status, off.error) == ("failed", "sms_disabled")
    assert (await store.get(reference)).status == "CONFIRMED"  # type: ignore[union-attr]


async def test_status_changes_are_texted_only_to_callers_who_opted_in(db: Database) -> None:
    store, opted, _ = await booked(db)
    _, silent, _ = await booked(db)
    sms = FakeSms()
    notifications = NotificationService(db.sessionmaker, sms)
    dispatch = DispatchService(store, None, [notifications.notify_status])
    await store.enable_sms_updates(opted)
    for reference in (opted, silent):
        for status in ("ASSIGNED", "EN_ROUTE"):
            await dispatch.change_status(reference, status, actor="simulator")
    await dispatch.change_status(opted, "CANCELLED", actor="caller", note="found help")
    texts = [body for _, body in sms.sent]
    assert len(texts) == 2  # EN_ROUTE and CANCELLED (ASSIGNED is not texted); nothing for the other booking
    assert "on the way" in texts[0] and "cancelled" in texts[1] and all(opted in t for t in texts)
    assert [r.kind for r in await rows(db, f"sms:cancelled:{opted}")] == ["cancellation"]


async def test_confirmation_tool_sends_once_with_consent(db: Database) -> None:
    store, reference, state = await booked(db)
    sms = FakeSms()
    ctx = make_ctx(enable_sms=True)
    ctx.services.bookings = store
    ctx.services.notifications = NotificationService(db.sessionmaker, sms)
    ctx.state = state
    state.booking_reference, state.booking_created_at = reference, time.time() - 5
    executor = ToolExecutor(build_registry())

    async def run(name: str, **args) -> dict:
        call = types.FunctionCall(id=f"{name}-{time.time_ns()}", name=name, args=args)
        return (await executor.execute(call, ctx)).response.response

    assert (await run("send_sms_confirmation", caller_consented=True))["result"]["reason"] == "caller_did_not_agree"
    ctx.caller_input.add_speech("Yes please, text me", at=time.time())
    result = (await run("send_sms_confirmation", caller_consented=True))["result"]
    assert result["sent"] is True and result["delivery_confirmed"] is False
    assert reference in sms.sent[0][1] and "USD" in sms.sent[0][1] and "simulated" in sms.sent[0][1]
    async with db.sessionmaker() as session:
        assert await session.scalar(select(m.Booking.sms_updates).where(m.Booking.reference == reference))

    # A repeated identical call is replayed from the side-effect cache, never sent twice.
    assert (await run("send_sms_confirmation", caller_consented=True))["result"]["sent"] is True
    assert len(sms.sent) == 1
    ctx.completed_side_effects.clear()
    ctx.settings = make_settings(enable_sms=False)
    assert (await run("send_sms_confirmation", caller_consented=True))["result"]["reason"] == "sms_disabled"


def test_confirmation_text_contents() -> None:
    text = confirmation_text(
        reference="RR-7KQ2MX", service="flat_tyre", provider="Valley Roadside (simulated)", price=95.0,
        currency="USD", eta_minutes=28,
    )  # fmt: skip
    assert "RR-7KQ2MX" in text and "Flat tyre" in text and "95 USD" in text and "28 min" in text
    assert "STOP" in text and len(text) < 320


def twilio_client():
    from app.main import create_app
    from tests.unit.test_location_matching import FakeRouter
    from tests.unit.test_tools import FakeGeocoder

    settings = make_settings(
        twilio_auth_token=TEST_AUTH_TOKEN, twilio_account_sid=TEST_ACCOUNT_SID, public_base_url=TEST_PUBLIC_URL
    )
    return TestClient(create_app(settings, geocoder=FakeGeocoder(), router=FakeRouter())), settings


async def test_sms_status_webhook(db: Database) -> None:
    _, reference, state = await booked(db)
    client, settings = twilio_client()
    with client:
        service: NotificationService = client.app.state.notifications  # type: ignore[attr-defined]
        service.sms = FakeSms()
        sent = client.portal.call(
            lambda: service.send(
                kind="status_update", call_sid=state.call_sid, body="x", idempotency_key=f"w:{reference}"
            )
        )
        params = {"MessageSid": sent.message_sid, "MessageStatus": "delivered", "AccountSid": TEST_ACCOUNT_SID}
        assert client.post("/sms/status", data=params).status_code == 403  # unsigned
        signed = client.post(
            "/sms/status", data=params, headers={"X-Twilio-Signature": sign(settings, "/sms/status", params)}
        )
        assert signed.status_code == 204
    [row] = await rows(db, f"w:{reference}")
    assert row.status == "delivered"


# --------------------------------------------------------------------------- human handoff


def test_handoff_summary_and_twiml() -> None:
    state = CallState(
        call_sid="CA" + "3" * 32,
        safety=SafetyStatus.SAFE,
        service_category=ServiceCategory.TOWING,
        issue_summary="engine overheated",
        vehicle=Vehicle(make="Ford", model="Focus", colour="red", plate="SECRET9"),
        booking_reference="RR-7KQ2MX",
        booking_status="CONFIRMED",
    )
    summary = handoff_summary(state, "caller wants a person")
    assert "towing" in summary and "safe" in summary and "red Ford Focus" in summary
    assert "R R 7 K Q 2 M X" in summary and "caller wants a person" in summary and "SECRET9" not in summary
    root = ET.fromstring(str(handoff_twiml("+15550009999", "+15550001111", "https://x.test/voice/handoff-whisper/t")))  # noqa: S314
    number = root.find("Dial/Number")
    assert number is not None and number.text == "+15550009999" and number.get("url").endswith("/t")
    assert root.find("Say") is not None


async def test_whisper_endpoint_and_handoff_record(db: Database) -> None:
    from app.voice.twilio_stream import prepare_handoff

    client, settings = twilio_client()
    call_sid = "CA" + secrets.token_hex(16)
    with client:
        app_state = client.app.state  # type: ignore[attr-defined]
        state = CallState(call_sid=call_sid, service_category=ServiceCategory.LOCKOUT, handoff_reason="locked out")
        url = client.portal.call(prepare_handoff, app_state, settings, call_sid, state)
        assert url and url.startswith(TEST_PUBLIC_URL + "/voice/handoff-whisper/")
        path = url.removeprefix(TEST_PUBLIC_URL)
        params = {"CallSid": "CA" + "9" * 32, "AccountSid": TEST_ACCOUNT_SID}
        assert client.post(path, data=params).status_code == 403
        whisper = client.post(path, data=params, headers={"X-Twilio-Signature": sign(settings, path, params)})
        assert whisper.status_code == 200 and "lockout" in whisper.text and "locked out" in whisper.text
    async with db.sessionmaker() as session:
        audit = await session.scalar(
            select(m.AuditLog).where(m.AuditLog.entity_id == call_sid, m.AuditLog.action == "call.handoff")
        )
    assert audit is not None and "lockout" in audit.details["summary"]


async def test_handoff_tool_records_reason_and_unavailable_path() -> None:
    executor = ToolExecutor(build_registry())
    ctx = make_ctx()
    ctx.state.safety = SafetyStatus.SAFE
    call = types.FunctionCall(id="h1", name="request_human_handoff", args={"reason": "complex claim"})
    off = (await executor.execute(call, ctx)).response.response["result"]
    assert off["available"] is False and "911" in off["instruction"]
    ended: list[str] = []
    ctx = make_ctx(enable_human_handoff=True, human_handoff_number="+15550009999")
    ctx.request_end = ended.append
    on = (await executor.execute(call, ctx)).response.response["result"]
    assert on["available"] is True and ended == ["handoff"] and ctx.state.handoff_reason == "complex claim"
    assert Database(TEST_DATABASE_URL) is not None
