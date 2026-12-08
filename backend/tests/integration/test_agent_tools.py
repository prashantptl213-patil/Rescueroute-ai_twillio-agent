"""Phase 5: tools against real Redis, and tool calls flowing through the call bridge."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from google.genai import types
from redis.asyncio import Redis

from app.agent.state import CallStateStore
from app.database.connection import Database
from app.services.bookings import PgBookingStore
from app.tools.context import ToolContext, ToolServices
from app.tools.definitions import build_registry
from app.tools.executor import ToolExecutor
from app.tools.setup import load_catalog
from app.voice.gemini_live import ToolCallCancelled, ToolCallRequest
from tests.conftest import TEST_DATABASE_URL, TEST_REDIS_URL, make_settings
from tests.fakes import FakeLiveFactory
from tests.integration.test_health import services_up
from tests.integration.test_media_stream import (
    RecordingRedirector,
    answer_call,
    start_messages,
    stop_message,
    ws_headers,
)
from tests.twilio_helpers import TEST_ACCOUNT_SID, TEST_AUTH_TOKEN, TEST_PUBLIC_URL, new_call_sid
from tests.unit.test_tools import FakeGeocoder

pytestmark = [pytest.mark.integration, services_up]


async def call(executor: ToolExecutor, ctx: ToolContext, name: str, **args) -> dict:
    outcome = await executor.execute(types.FunctionCall(id=f"id-{name}", name=name, args=args), ctx)
    return outcome.response.response


async def test_booking_flow_persists_and_is_idempotent() -> None:
    settings = make_settings()
    redis = Redis.from_url(TEST_REDIS_URL)
    database = Database(TEST_DATABASE_URL)
    try:
        catalog = await load_catalog(settings, redis, database)
        bookings = PgBookingStore(database.sessionmaker)
        services = ToolServices(FakeGeocoder(), catalog, bookings)
        store = CallStateStore(redis, ttl_seconds=60)
        call_sid = new_call_sid()
        ctx = ToolContext(settings=settings, state=await store.load(call_sid, caller="+1******0000"), services=services)
        executor = ToolExecutor(build_registry())

        await call(executor, ctx, "check_safety", caller_safe=True)
        await call(executor, ctx, "classify_service_request", description="I ran out of gas")
        await call(executor, ctx, "collect_vehicle_details", make="Toyota", model="Corolla")
        await call(executor, ctx, "resolve_location", description="Main St Springfield")
        await call(executor, ctx, "confirm_location", candidate_id="L1")
        found = await call(executor, ctx, "find_available_providers")
        best = found["result"]["providers"][0]["provider_id"]
        quote = (await call(executor, ctx, "generate_quote", provider_id=best))["result"]
        ctx.caller_input.add_speech("yes please")
        assert (await call(executor, ctx, "confirm_booking", quote_id=quote["quote_id"]))["result"]["confirmed"]
        created = (await call(executor, ctx, "create_booking", quote_id=quote["quote_id"]))["result"]
        await store.save(ctx.state)

        # A retry returns the same booking.
        again, was_created = await bookings.create(ctx.state, ctx.state.quote, ctx.state.confirmation)
        assert not was_created and again.reference == created["booking_reference"]

        # State survives a reload (as after a Gemini reconnect or on another process).
        reloaded = await store.load(call_sid)
        assert reloaded.booking_reference == created["booking_reference"]
        assert reloaded.service_category.value == "fuel_delivery"
        assert 0 < await redis.ttl(f"rr:call:{call_sid}:state") <= 60

        # Cancelling needs the caller to ask.
        refused = await call(executor, ctx, "cancel_booking")
        assert refused["result"]["cancelled"] is False
        ctx.caller_input.add_speech(" actually please cancel it")
        cancelled = await call(executor, ctx, "cancel_booking", reason="no longer needed")
        assert cancelled["result"]["status"] == "CANCELLED"
        assert (await bookings.get(created["booking_reference"])).status == "CANCELLED"
    finally:
        await redis.aclose()
        await database.dispose()


async def test_state_is_isolated_per_call() -> None:
    redis = Redis.from_url(TEST_REDIS_URL)
    try:
        store = CallStateStore(redis, ttl_seconds=60)
        a, b = new_call_sid(), new_call_sid()
        state_a = await store.load(a)
        state_a.issue_summary = "battery"
        await store.save(state_a)
        assert (await store.load(b)).issue_summary is None
        assert (await store.load(a)).issue_summary == "battery"
    finally:
        await redis.aclose()


# --------------------------------------------------------------------------- through the bridge


def make_client(fake: FakeLiveFactory):
    from fastapi.testclient import TestClient

    from app.main import create_app

    settings = make_settings(
        twilio_auth_token=TEST_AUTH_TOKEN,
        twilio_account_sid=TEST_ACCOUNT_SID,
        public_base_url=TEST_PUBLIC_URL,
        google_api_key="AIza" + "k" * 35,
    )
    app = create_app(settings, live_factory=fake, call_redirector=RecordingRedirector(), geocoder=FakeGeocoder())
    return TestClient(app), settings


def wait_for(predicate, limit_s: float = 3.0) -> None:
    deadline = time.monotonic() + limit_s
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met")
        time.sleep(0.02)


def test_tool_calls_run_and_responses_go_to_the_right_ids() -> None:
    calls = (
        types.FunctionCall(id="fc-1", name="check_safety", args={"caller_safe": True}),
        types.FunctionCall(id="fc-2", name="classify_service_request", args={"description": "flat tyre"}),
        types.FunctionCall(id="fc-3", name="delete_everything", args={}),
    )
    fake = FakeLiveFactory(script=[ToolCallRequest(calls)])
    client, settings = make_client(fake)
    call_sid = new_call_sid()
    with client:
        token = answer_call(client, settings, call_sid)
        with client.websocket_connect("/ws/media", headers=ws_headers()) as ws:
            for message in start_messages(call_sid, token):
                ws.send_text(message)
            wait_for(lambda: fake.sessions and len(fake.sessions[0].tool_responses) == 3)
            ws.send_text(stop_message())

    session = fake.sessions[0]
    config = session.config
    names = {d.name for d in config.tools[0].function_declarations}
    assert "create_booking" in names and len(names) == 16
    assert "Tool rules" in str(config.system_instruction)
    by_id = {r.id: r.response for r in session.tool_responses}
    assert by_id["fc-1"]["ok"] and by_id["fc-1"]["result"]["status"] == "safe"
    assert by_id["fc-2"]["result"]["service"] == "flat_tyre"
    assert by_id["fc-3"]["error"]["code"] == "unknown_tool"

    from tests.integration.test_voice_webhook import _redis_hash

    async def tool_log() -> list[dict]:
        redis = Redis.from_url(TEST_REDIS_URL, decode_responses=True)
        try:
            return [json.loads(x) for x in await redis.lrange(f"rr:call:{call_sid}:tools", 0, -1)]
        finally:
            await redis.aclose()

    log = asyncio.run(tool_log())
    assert [e["tool"] for e in log] == ["check_safety", "classify_service_request", "delete_everything"]
    assert all("duration_ms" in e for e in log)
    assert _redis_hash(call_sid)["workflow_stage"] == "vehicle"


def test_cancelled_tool_call_gets_no_response() -> None:
    calls = (types.FunctionCall(id="fc-x", name="resolve_location", args={"description": "Main St"}),)
    fake = FakeLiveFactory(script=[ToolCallRequest(calls), ToolCallCancelled(("fc-x",))])
    client, settings = make_client(fake)
    call_sid = new_call_sid()
    with client:
        token = answer_call(client, settings, call_sid)
        with client.websocket_connect("/ws/media", headers=ws_headers()) as ws:
            for message in start_messages(call_sid, token):
                ws.send_text(message)
            time.sleep(0.5)
            ws.send_text(stop_message())
    assert fake.sessions[0].tool_responses == []
