"""Phase 7: geocoding validation, routing with fallback, configurable ranking, provider eligibility."""

from __future__ import annotations

import dataclasses
import math
import time
from datetime import UTC, datetime
from datetime import time as dtime

import httpx
import pytest
from google.genai import types

from app.agent.state import CallState, LocationCandidate, SafetyStatus, ServiceCategory
from app.services.geo import DISPATCH_MINUTES
from app.services.geocoding import NominatimGeocoder, precision_of
from app.services.matching import (
    ProviderMatcher,
    RankingWeights,
    build_option,
    component_scores,
    route_or_estimate,
)
from app.services.providers import ProviderCatalog, generate_demo_providers
from app.services.routing import OsrmRouter, Route
from app.services.sms import SentMessage, SmsError
from app.tools.context import ToolContext
from app.tools.definitions import build_registry
from app.tools.executor import ToolExecutor
from tests.conftest import make_settings
from tests.unit.test_tools import FakeGeocoder, make_ctx

NOON_UTC = datetime(2026, 12, 8, 17, 0, tzinfo=UTC)  # 12:00 in Massachusetts


# --------------------------------------------------------------------------- ranking


def test_weights_are_normalised_and_validated() -> None:
    w = RankingWeights.normalised(eta=4, distance=2.5, rating=2, affordability=1.5)
    assert math.isclose(w.eta + w.distance + w.rating + w.affordability, 1.0)
    assert math.isclose(w.eta, 0.4)
    with pytest.raises(ValueError, match="non-negative"):
        RankingWeights.normalised(eta=0, distance=0, rating=0, affordability=0)
    with pytest.raises(ValueError, match="RANKING_WEIGHT"):
        make_settings(ranking_weight_eta=0, ranking_weight_distance=0, ranking_weight_rating=0,
                      ranking_weight_affordability=0)  # fmt: skip
    settings = make_settings(ranking_weight_eta=1, ranking_weight_distance=0, ranking_weight_rating=0,
                             ranking_weight_affordability=0)  # fmt: skip
    assert RankingWeights.from_settings(settings) == RankingWeights(1.0, 0.0, 0.0, 0.0)


def test_component_scores_use_fixed_bounds() -> None:
    best = component_scores(
        eta_minutes=DISPATCH_MINUTES, distance_km=0, rating=5, price=40, service=ServiceCategory.BATTERY
    )
    assert best == {"eta": 1.0, "distance": 1.0, "rating": 1.0, "affordability": 1.0}
    worst = component_scores(eta_minutes=500, distance_km=500, rating=1, price=10_000, service=ServiceCategory.BATTERY)
    assert worst == {"eta": 0.0, "distance": 0.0, "rating": 0.0, "affordability": 0.0}
    mid = component_scores(eta_minutes=50, distance_km=30, rating=3, price=170, service=ServiceCategory.BATTERY)
    assert all(0 < v < 1 for v in mid.values())


def test_a_providers_score_does_not_depend_on_the_other_candidates() -> None:
    settings = make_settings()
    providers = generate_demo_providers(settings)
    weights = RankingWeights.from_settings(settings)
    p = next(p for p in providers if ServiceCategory.BATTERY in p.services)
    alone = build_option(p, ServiceCategory.BATTERY, 10.0, None, weights)
    again = build_option(p, ServiceCategory.BATTERY, 10.0, None, weights)
    assert alone.score == again.score < 1.0  # a single candidate is not automatically perfect
    assert set(alone.components) == {"eta", "distance", "rating", "affordability"}


async def test_weights_change_the_ranking() -> None:
    settings = make_settings()
    catalog = ProviderCatalog(generate_demo_providers(settings))
    lat, lon = settings.demo_region_lat, settings.demo_region_lon

    async def ranked(**w: float) -> list:
        matcher = ProviderMatcher(catalog, None, RankingWeights.normalised(**w), routing_candidates=50)
        return await matcher.find(ServiceCategory.BATTERY, lat, lon, NOON_UTC, limit=50)

    by_eta = await ranked(eta=1, distance=0, rating=0, affordability=0)
    by_rating = await ranked(eta=0, distance=0, rating=1, affordability=0)
    assert [o.eta_minutes for o in by_eta] == sorted(o.eta_minutes for o in by_eta)
    assert [o.rating for o in by_rating] == sorted((o.rating for o in by_rating), reverse=True)
    assert by_eta[0].provider_id != by_rating[0].provider_id


def test_route_or_estimate() -> None:
    assert route_or_estimate(Route(distance_km=12.3, duration_min=14.2), 9.0) == (12.3, DISPATCH_MINUTES + 15, "route")
    road, eta, source = route_or_estimate(None, 10.0)
    assert (road, source) == (13.0, "estimate") and eta == DISPATCH_MINUTES + 20


# --------------------------------------------------------------------------- eligibility


def test_ineligible_providers_are_excluded() -> None:
    settings = make_settings()
    generated = next(p for p in generate_demo_providers(settings) if ServiceCategory.TOWING in p.services)
    base = dataclasses.replace(generated, available=True, current_active_jobs=0, opens=None, closes=None)
    here = (base.latitude, base.longitude)
    variants = {
        "ok": base,
        "unavailable": dataclasses.replace(base, provider_id="PRV-9001", available=False),
        "no_service": dataclasses.replace(base, provider_id="PRV-9002", services=frozenset({ServiceCategory.LOCKOUT})),
        "full": dataclasses.replace(base, provider_id="PRV-9003", max_active_jobs=2, current_active_jobs=2),
        "closed": dataclasses.replace(base, provider_id="PRV-9004", opens=dtime(7), closes=dtime(8)),
        "far": dataclasses.replace(base, provider_id="PRV-9005", latitude=base.latitude + 2),
        "bad_coordinates": dataclasses.replace(base, provider_id="PRV-9006", latitude=float("nan")),
        "out_of_range": dataclasses.replace(base, provider_id="PRV-9007", latitude=123.0),
    }
    catalog = ProviderCatalog(list(variants.values()))
    found = [p.provider_id for p, _ in catalog.candidates(ServiceCategory.TOWING, *here, NOON_UTC)]
    assert found == [base.provider_id]


# --------------------------------------------------------------------------- routing


class FakeRouter:
    def __init__(self, routes: dict[tuple[float, float], Route | None] | None = None, fail: bool = False) -> None:
        self.routes = routes or {}
        self.fail = fail
        self.calls: list[int] = []

    async def table(self, sources, destination):
        self.calls.append(len(sources))
        if self.fail:
            return [None] * len(sources)
        return [self.routes.get(s, Route(distance_km=5.0, duration_min=8.0)) for s in sources]


async def test_matcher_uses_routes_and_falls_back_per_provider() -> None:
    settings = make_settings()
    catalog = ProviderCatalog(generate_demo_providers(settings))
    lat, lon = settings.demo_region_lat, settings.demo_region_lon
    nearest = catalog.candidates(ServiceCategory.BATTERY, lat, lon, NOON_UTC)[:4]
    unroutable = (nearest[0][0].latitude, nearest[0][0].longitude)
    router = FakeRouter({unroutable: None})
    matcher = ProviderMatcher(catalog, router, RankingWeights.from_settings(settings), routing_candidates=4)
    options = await matcher.find(ServiceCategory.BATTERY, lat, lon, NOON_UTC, limit=4)
    assert router.calls == [4]  # one table request for the nearest four
    sources = {o.provider_id: o.eta_source for o in options}
    assert sources[nearest[0][0].provider_id] == "estimate"
    assert sum(s == "route" for s in sources.values()) == 3

    down = ProviderMatcher(catalog, FakeRouter(fail=True), RankingWeights.from_settings(settings))
    assert all(o.eta_source == "estimate" for o in await down.find(ServiceCategory.BATTERY, lat, lon, NOON_UTC))


def osrm_transport(handler_log: list[httpx.Request], body: dict | None = None, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        handler_log.append(request)
        if body is None:
            raise httpx.ConnectError("unreachable")
        return httpx.Response(status, json=body)

    return httpx.MockTransport(handler)


async def test_osrm_router_parses_caches_and_cools_down() -> None:
    settings = make_settings()
    requests: list[httpx.Request] = []
    body = {"code": "Ok", "durations": [[600.0], [None]], "distances": [[9876.0], [None]]}
    router = OsrmRouter(settings, client=httpx.AsyncClient(transport=osrm_transport(requests, body)))
    sources = [(42.2, -72.7), (42.0, -72.5)]
    routes = await router.table(sources, (42.1, -72.6))
    assert routes == [Route(distance_km=9.9, duration_min=10.0), None]
    url = requests[0].url
    assert url.path == "/table/v1/driving/-72.700000,42.200000;-72.500000,42.000000;-72.600000,42.100000"
    assert url.params["sources"] == "0;1" and url.params["destinations"] == "2"
    assert await router.table(sources, (42.1, -72.6)) == routes and len(requests) == 1  # cached

    failing: list[httpx.Request] = []
    broken = OsrmRouter(settings, client=httpx.AsyncClient(transport=osrm_transport(failing)))
    assert await broken.table(sources, (42.1, -72.6)) == [None, None]
    assert await broken.table([(42.3, -72.6)], (42.1, -72.6)) == [None]
    assert len(failing) == 1 and not broken.available  # cool-down: no request hammering a dead server

    bad: list[httpx.Request] = []
    no_route = OsrmRouter(settings, client=httpx.AsyncClient(transport=osrm_transport(bad, {"code": "NoTable"})))
    assert await no_route.table(sources, (42.1, -72.6)) == [None, None]
    invalid = OsrmRouter(settings, client=httpx.AsyncClient(transport=osrm_transport(bad, body)))
    assert await invalid.table([(float("nan"), 0.0)], (42.1, -72.6)) == [None]


# --------------------------------------------------------------------------- geocoding


async def test_geocoder_zip_codes_precision_and_validation() -> None:
    settings = make_settings()
    seen: list[httpx.Request] = []
    rows = [
        {"display_name": "Far Town, Somewhere", "lat": "45.0", "lon": "-75.0", "addresstype": "town"},
        {"display_name": "Holyoke, MA 01040", "lat": "42.2", "lon": "-72.6", "addresstype": "postcode"},
        {"display_name": "Broken", "lat": "nan", "lon": "-72.6"},
        {"display_name": "Bad", "lat": "95", "lon": "-72.6"},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/reverse":
            return httpx.Response(200, json={"display_name": "12 Main Street, Holyoke"})
        return httpx.Response(200, json=rows)

    geocoder = NominatimGeocoder(settings, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    found = await geocoder.search(" 01040 ")
    assert seen[0].url.params["postalcode"] == "01040" and "q" not in seen[0].url.params
    assert [c.label for c in found] == ["Holyoke, MA 01040", "Far Town, Somewhere"]  # invalid dropped, nearest first
    assert found[0].precision == "area" and found[0].distance_from_region_km < 20
    await geocoder.search("Holyoke Mall")
    assert seen[1].url.params["q"] == "Holyoke Mall"
    assert await geocoder.reverse(42.2, -72.6) == "12 Main Street, Holyoke"
    assert await geocoder.reverse(float("nan"), 0) is None
    assert precision_of("road") == "street" and precision_of("city") == "area" and precision_of("mall") == "exact"


def _area(cid: str, lat: float, lon: float, label: str, km: float, precision: str = "exact") -> LocationCandidate:
    return LocationCandidate(
        candidate_id=cid, label=label, latitude=lat, longitude=lon, precision=precision, distance_from_region_km=km
    )


async def run(ctx: ToolContext, name: str, **args) -> dict:
    executor = ToolExecutor(build_registry())
    outcome = await executor.execute(types.FunctionCall(id=f"id-{name}", name=name, args=args), ctx)
    return outcome.response.response


async def test_resolve_location_rejects_places_outside_the_service_area() -> None:
    ctx = make_ctx()
    ctx.services.geocoder = FakeGeocoder([_area("L1", 40.7, -74.0, "Main Street, New York", 230.0)])
    body = await run(ctx, "resolve_location", description="Main Street")
    assert body["result"]["status"] == "outside_service_area"
    assert ctx.state.location_candidates == []  # nothing the agent could confirm

    ctx.services.geocoder = FakeGeocoder(
        [_area("L1", 40.7, -74.0, "Far", 230.0), _area("L2", 42.2, -72.6, "Holyoke, MA", 12.0, "area")]
    )
    body = await run(ctx, "resolve_location", description="Holyoke")
    result = body["result"]
    assert result["status"] == "single_match" and result["candidates"][0]["candidate_id"] == "L1"
    assert "landmark" in result["instruction"]  # area-level match: ask for more detail


class FakeSms:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail = fail

    async def send_to_caller(self, call_sid: str, body: str) -> SentMessage:
        if self.fail:
            raise SmsError("down")
        self.sent.append((call_sid, body))
        return SentMessage(sid="SM" + "0" * 32, status="queued")


class FakeLinks:
    async def create(self, call_sid: str) -> str:
        return "tok_" + "x" * 20


def gps_ctx(sms: FakeSms | None) -> ToolContext:
    ctx = make_ctx(public_base_url="https://example.test")
    ctx.state = CallState(call_sid="CA" + "2" * 32, safety=SafetyStatus.SAFE)
    ctx.services.sms = sms  # type: ignore[assignment]
    ctx.services.links = FakeLinks()  # type: ignore[assignment]
    return ctx


async def test_location_link_requires_sms_and_the_callers_own_yes() -> None:
    ctx = gps_ctx(None)
    body = await run(ctx, "send_location_link", caller_consented=True)
    assert body["result"]["reason"] == "sms_not_available"

    sms = FakeSms()
    ctx = gps_ctx(sms)
    ctx.caller_input.add_speech("I'd rather not", at=time.time())
    body = await run(ctx, "send_location_link", caller_consented=True)
    assert body["result"]["reason"] == "caller_did_not_agree" and sms.sent == []

    ctx = gps_ctx(sms)
    ctx.caller_input.add_speech("Yes, please text me", at=time.time())
    body = await run(ctx, "send_location_link", caller_consented=True)
    assert body["result"]["sent"] is True and body["result"]["delivery_confirmed"] is False
    assert sms.sent[0][0] == ctx.state.call_sid and "https://example.test/l/tok_" in sms.sent[0][1]

    ctx = gps_ctx(FakeSms(fail=True))
    ctx.caller_input.add_speech("yes", at=time.time())
    body = await run(ctx, "send_location_link", caller_consented=True)
    assert body["result"]["reason"] == "sms_failed"
