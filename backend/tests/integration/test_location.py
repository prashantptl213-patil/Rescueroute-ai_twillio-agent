"""Phase 7: GPS location-sharing links (Redis + HTTP page) and the agent tools that use them."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from google.genai import types
from redis.asyncio import Redis

from app.agent.state import CallState, SafetyStatus
from app.services.location_link import InvalidSharedLocationError, LocationLinks
from app.tools.definitions import build_registry
from app.tools.executor import ToolExecutor
from tests.conftest import TEST_REDIS_URL, make_settings
from tests.integration.test_health import services_up
from tests.twilio_helpers import new_call_sid
from tests.unit.test_location_matching import FakeRouter
from tests.unit.test_tools import FakeGeocoder, make_ctx

pytestmark = [pytest.mark.integration, services_up]


@pytest.fixture
async def links():
    redis = Redis.from_url(TEST_REDIS_URL)
    yield LocationLinks(redis, link_ttl_seconds=60, session_ttl_seconds=60)
    await redis.aclose()


async def test_links_are_bound_to_a_call_single_use_and_validated(links: LocationLinks) -> None:
    call_sid = new_call_sid()
    token = await links.create(call_sid)
    assert len(token) >= 20 and await links.call_for(token) == call_sid
    with pytest.raises(InvalidSharedLocationError):
        await links.submit(token, 91.0, 0.0, 10.0)
    with pytest.raises(InvalidSharedLocationError):
        await links.submit(token, 42.1, -72.6, 50_000.0)  # far too vague to dispatch to
    assert await links.submit(token, 42.1, -72.6, 12.0) == call_sid
    assert await links.submit(token, 42.1, -72.6, 12.0) is None  # used up
    shared = await links.shared(call_sid)
    assert shared is not None and (shared.latitude, shared.longitude, shared.accuracy_m) == (42.1, -72.6, 12.0)
    assert await links.call_for("not-a-real-token-at-all") is None


async def test_check_shared_location_then_confirm(links: LocationLinks) -> None:
    ctx = make_ctx()
    ctx.state = CallState(call_sid=new_call_sid(), safety=SafetyStatus.SAFE)
    ctx.services.links = links
    executor = ToolExecutor(build_registry())

    async def run(name: str, **args) -> dict:
        outcome = await executor.execute(types.FunctionCall(id=f"id-{name}", name=name, args=args), ctx)
        return outcome.response.response

    import app.tools.definitions as definitions

    original = definitions.LOCATION_WAIT_S
    definitions.LOCATION_WAIT_S = 0.2
    try:
        waiting = await run("check_shared_location")
    finally:
        definitions.LOCATION_WAIT_S = original
    assert waiting["result"]["status"] == "not_received_yet"

    token = await links.create(ctx.state.call_sid)
    await links.submit(token, ctx.settings.demo_region_lat + 0.01, ctx.settings.demo_region_lon, 15.0)
    received = (await run("check_shared_location"))["result"]
    assert received["status"] == "received" and received["accuracy_m"] == 15
    assert received["candidates"][0]["label"] == "Shared Point Road, Springfield, MA"  # reverse geocoded
    confirmed = await run("confirm_location", candidate_id="L1")
    assert confirmed["ok"] and ctx.state.location is not None and ctx.state.location.source == "gps_link"

    far = await links.create(ctx.state.call_sid)
    await links.submit(far, 40.71, -74.0, 10.0)  # New York: outside the demo service area
    assert (await run("check_shared_location"))["result"]["status"] == "outside_service_area"


def test_location_page_and_post_endpoint() -> None:
    from app.main import create_app

    settings = make_settings()
    app = create_app(settings, geocoder=FakeGeocoder(), router=FakeRouter())
    with TestClient(app) as client:
        links: LocationLinks = app.state.tools.services.links
        call_sid = new_call_sid()
        token = client.portal.call(links.create, call_sid)

        page = client.get(f"/l/{token}")
        assert page.status_code == 200
        csp = page.headers["content-security-policy"]
        nonce = re.search(r"'nonce-([^']+)'", csp).group(1)  # type: ignore[union-attr]
        assert f'<script nonce="{nonce}">' in page.text and "default-src 'none'" in csp
        assert page.headers["referrer-policy"] == "no-referrer" and page.headers["cache-control"] == "no-store"
        assert "Share my location" in page.text and "simulated" in page.text

        assert client.get("/l/unknown-token-abcdefghijkl").status_code == 404
        assert client.get("/l/<script>").status_code == 404
        bad = client.post(f"/l/{token}", json={"latitude": 42.1, "longitude": -72.6, "accuracy": 99_999})
        assert bad.status_code == 422
        ok = client.post(f"/l/{token}", json={"latitude": 42.1, "longitude": -72.6, "accuracy": 20})
        assert ok.status_code == 204
        again = client.post(f"/l/{token}", json={"latitude": 42.1, "longitude": -72.6, "accuracy": 20})
        assert again.status_code == 404
        assert client.get(f"/l/{token}").status_code == 404  # the page expires with the link
        shared = client.portal.call(links.shared, call_sid)
        assert shared is not None and shared.accuracy_m == 20
