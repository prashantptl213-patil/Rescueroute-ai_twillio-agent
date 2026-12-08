"""Phase 5: tool registry, executor safety rules, workflow, confirmation, providers, geocoding."""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
import time
from datetime import UTC, datetime

import httpx
import pytest
from google.genai import types

from app.agent.confirmation import CallerInputLog, asks_to_cancel, is_affirmative
from app.agent.state import (
    CallState,
    ConfirmedLocation,
    LocationCandidate,
    ProviderOption,
    SafetyStatus,
    ServiceCategory,
    Vehicle,
    WorkflowStage,
)
from app.agent.workflow import derive_stage
from app.database.models import BOOKING_STATUSES
from app.services.bookings import ACTIVE_STATUSES, TRANSITIONS
from app.services.geo import estimate_road, haversine_km
from app.services.geocoding import GeocodingError, NominatimGeocoder
from app.services.matching import ProviderMatcher, RankingWeights
from app.services.providers import BASE_PRICE, ProviderCatalog, generate_demo_providers
from app.tools.context import ToolContext, ToolServices
from app.tools.definitions import build_registry
from app.tools.executor import ToolExecutor
from app.tools.registry import NoArgs, ToolRegistry, ToolSpec
from tests.conftest import make_settings

SPEC_TOOLS = {
    "check_safety",
    "collect_vehicle_details",
    "classify_service_request",
    "resolve_location",
    "confirm_location",
    "find_available_providers",
    "calculate_route",
    "calculate_eta",
    "generate_quote",
    "get_service_alternatives",
    "confirm_booking",
    "create_booking",
    "get_booking_status",
    "cancel_booking",
    "send_sms_confirmation",
    "request_human_handoff",
    # Phase 7: consented GPS location sharing
    "send_location_link",
    "check_shared_location",
    # Phase 8: returning callers
    "lookup_booking",
}


class FakeGeocoder:
    def __init__(self, candidates: list[LocationCandidate] | None = None, error: bool = False) -> None:
        self.candidates = candidates if candidates is not None else [_candidate()]
        self.error = error
        self.queries: list[str] = []

    async def search(self, query: str) -> list[LocationCandidate]:
        self.queries.append(query)
        if self.error:
            raise GeocodingError("down")
        return self.candidates

    async def reverse(self, latitude: float, longitude: float) -> str | None:
        return "Shared Point Road, Springfield, MA"


def _candidate(cid: str = "L1", lat: float = 42.1015, lon: float = -72.5898) -> LocationCandidate:
    return LocationCandidate(candidate_id=cid, label="Main Street, Springfield, MA", latitude=lat, longitude=lon)


class MemoryBookings:
    """BookingStore stand-in for unit tests (the Redis one is covered by integration tests)."""

    def __init__(self) -> None:
        self.by_quote: dict = {}
        self.by_ref: dict = {}

    async def create(self, state, quote, confirmation):
        call_sid = state.call_sid
        from app.services.bookings import Booking, new_reference

        if quote.quote_id in self.by_quote:
            return self.by_quote[quote.quote_id], False
        booking = Booking(
            reference=new_reference(),
            call_sid=call_sid,
            quote_id=quote.quote_id,
            provider_id=quote.provider_id,
            provider_name=quote.provider_name,
            service=quote.service.value,
            price=quote.price,
            currency=quote.currency,
            eta_minutes=quote.eta_minutes,
            status="CONFIRMED",
            confirmed_by=confirmation.method,
            created_at=time.time(),
        )
        self.by_quote[quote.quote_id] = booking
        self.by_ref[booking.reference] = booking
        return booking, True

    async def get(self, reference):
        return self.by_ref.get(reference)

    async def set_status(self, booking, status, *, actor="agent", note=None):
        booking.status = status
        return booking


def make_ctx(**settings_overrides) -> ToolContext:
    settings = make_settings(**settings_overrides)
    services = ToolServices(
        geocoder=FakeGeocoder(),
        catalog=ProviderCatalog(generate_demo_providers(settings)),
        bookings=MemoryBookings(),  # type: ignore[arg-type]
    )
    return ToolContext(settings=settings, state=CallState(call_sid="CA" + "1" * 32), services=services)


def fc(name: str, call_id: str = "call-1", **args) -> types.FunctionCall:
    return types.FunctionCall(id=call_id, name=name, args=args)


async def run(executor: ToolExecutor, ctx: ToolContext, name: str, **args) -> dict:
    outcome = await executor.execute(fc(name, **args), ctx)
    assert outcome.response.name == name
    return outcome.response.response


# --------------------------------------------------------------------------- registry


def test_registry_has_exactly_the_specified_tools_all_blocking() -> None:
    registry = build_registry()
    assert set(registry.names) == SPEC_TOOLS
    declarations = registry.gemini_tools()[0].function_declarations
    assert {d.name for d in declarations} == SPEC_TOOLS
    for declaration in declarations:
        assert declaration.behavior == types.Behavior.BLOCKING
        text = json.dumps(declaration.parameters_json_schema)
        assert "$ref" not in text and '"title"' not in text and "anyOf" not in text
        assert declaration.parameters_json_schema["type"] == "object"


def test_duplicate_tool_names_rejected() -> None:
    async def handler(args, ctx):
        return {}

    spec = ToolSpec("x", "x", NoArgs, handler)
    with pytest.raises(ValueError):
        ToolRegistry([spec, spec])


# --------------------------------------------------------------------------- executor


async def test_unknown_tool_and_response_id_preserved() -> None:
    ctx = make_ctx()
    outcome = await ToolExecutor(build_registry()).execute(fc("rm_rf", call_id="abc"), ctx)
    assert outcome.response.id == "abc"
    assert outcome.response.response["error"]["code"] == "unknown_tool"
    assert outcome.status == "unknown_tool"


async def test_invalid_and_extra_arguments_are_rejected_without_echoing_values() -> None:
    ctx = make_ctx()
    executor = ToolExecutor(build_registry())
    body = await run(executor, ctx, "collect_vehicle_details", year=1800, secret_field="AIzaLEAK")
    assert body["ok"] is False and body["error"]["code"] == "invalid_arguments"
    fields = {p["field"] for p in body["error"]["problems"]}
    assert {"year", "secret_field"} <= fields
    assert "AIzaLEAK" not in json.dumps(body)


async def test_preconditions_block_skipping_steps() -> None:
    ctx = make_ctx()
    executor = ToolExecutor(build_registry())
    body = await run(executor, ctx, "find_available_providers")
    assert body["error"]["code"] == "not_allowed_now"
    body = await run(executor, ctx, "create_booking", quote_id="Q-0000ABCD")
    assert body["error"]["code"] == "not_allowed_now"
    assert "next_step" in body and body["simulated"] is True


async def test_timeout_and_internal_errors_are_structured() -> None:
    async def slow(args, ctx):
        await asyncio.sleep(5)
        return {}

    async def broken(args, ctx):
        raise RuntimeError("password=hunter2")

    registry = ToolRegistry(
        [ToolSpec("slow", "s", NoArgs, slow, timeout_s=0.05), ToolSpec("broken", "b", NoArgs, broken)]
    )
    ctx = make_ctx()
    executor = ToolExecutor(registry)
    assert (await run(executor, ctx, "slow"))["error"]["code"] == "timeout"
    body = await run(executor, ctx, "broken")
    assert body["error"]["code"] == "internal_error"
    assert "hunter2" not in json.dumps(body)


async def test_side_effects_are_not_repeated_and_survive_cancellation() -> None:
    runs: list[int] = []
    finished = asyncio.Event()

    async def effect(args, ctx):
        runs.append(1)
        await asyncio.sleep(0.1)
        finished.set()
        return {"done": True}

    registry = ToolRegistry([ToolSpec("effect", "e", NoArgs, effect, side_effect=True)])
    ctx = make_ctx()
    executor = ToolExecutor(registry)
    # Cancel the caller of execute() half-way: the shielded side effect still completes.
    task = asyncio.create_task(executor.execute(fc("effect"), ctx))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(finished.wait(), 1)
    assert runs == [1]
    first = await run(executor, ctx, "effect")
    second = await run(executor, ctx, "effect")
    assert first["result"] == {"done": True}
    assert second["duplicate_request"] is True
    assert runs == [1, 1]  # once more for the first awaited call, never for the duplicate


# --------------------------------------------------------------------------- workflow


async def test_full_workflow_and_server_enforced_confirmation() -> None:
    ctx = make_ctx()
    executor = ToolExecutor(build_registry())
    assert derive_stage(ctx.state) is WorkflowStage.SAFETY

    assert (await run(executor, ctx, "check_safety", caller_safe=True))["result"]["status"] == "safe"
    body = await run(executor, ctx, "classify_service_request", description="my battery is dead, it won't start")
    assert body["result"]["service"] == "battery"
    await run(executor, ctx, "collect_vehicle_details", make="Honda", model="Civic", colour="blue")
    body = await run(executor, ctx, "resolve_location", description="Main Street Springfield")
    assert body["result"]["candidates"][0]["candidate_id"] == "L1"
    assert ctx.state.stage is WorkflowStage.LOCATION  # found, but not yet confirmed
    await run(executor, ctx, "confirm_location", candidate_id="L1", details="north side")
    body = await run(executor, ctx, "find_available_providers")
    providers = body["result"]["providers"]
    assert providers and all(p["eta_is_estimate"] for p in providers)
    best = providers[0]["provider_id"]
    quote = (await run(executor, ctx, "generate_quote", provider_id=best))["result"]
    assert quote["price"] > 0 and quote["currency"] == "USD"

    # The model tries to book without the caller agreeing.
    body = await run(executor, ctx, "create_booking", quote_id=quote["quote_id"])
    assert body["error"]["code"] == "not_allowed_now"
    ctx.caller_input.add_speech("hmm, that's too expensive, wait")
    body = await run(executor, ctx, "confirm_booking", quote_id=quote["quote_id"])
    assert body["result"]["confirmed"] is False

    ctx.caller_input.add_speech(" Yes, please go ahead and book it.")
    ctx.caller_input.speech = ctx.caller_input.speech[-1:]  # only the clear yes since the quote
    body = await run(executor, ctx, "confirm_booking", quote_id=quote["quote_id"])
    assert body["result"] == {"confirmed": True, "method": "voice"}
    booking = (await run(executor, ctx, "create_booking", quote_id=quote["quote_id"]))["result"]
    assert booking["booking_reference"].startswith("RR-")
    again = await run(executor, ctx, "create_booking", quote_id=quote["quote_id"])
    assert again["error"]["code"] == "not_allowed_now"  # already booked
    assert ctx.state.stage is WorkflowStage.BOOKED


async def test_dtmf_one_confirms() -> None:
    ctx = make_ctx()
    executor = ToolExecutor(build_registry())
    await _ready_for_quote(executor, ctx)
    quote = (await run(executor, ctx, "generate_quote", provider_id=ctx.state.providers[0].provider_id))["result"]
    ctx.caller_input.add_key("1")
    body = await run(executor, ctx, "confirm_booking", quote_id=quote["quote_id"])
    assert body["result"]["method"] == "dtmf"


async def test_yes_before_the_quote_does_not_count() -> None:
    ctx = make_ctx()
    executor = ToolExecutor(build_registry())
    await _ready_for_quote(executor, ctx)
    ctx.caller_input.add_speech("yes yes yes", at=time.time() - 60)
    quote = (await run(executor, ctx, "generate_quote", provider_id=ctx.state.providers[0].provider_id))["result"]
    started = time.monotonic()
    body = await run(executor, ctx, "confirm_booking", quote_id=quote["quote_id"])
    assert body["result"]["confirmed"] is False
    assert time.monotonic() - started >= 1.0  # waited for a late transcript


async def test_expired_quote_cannot_be_booked() -> None:
    ctx = make_ctx()
    executor = ToolExecutor(build_registry())
    await _ready_for_quote(executor, ctx)
    quote = (await run(executor, ctx, "generate_quote", provider_id=ctx.state.providers[0].provider_id))["result"]
    ctx.state.quote = ctx.state.quote.model_copy(update={"expires_at": time.time() - 1})
    body = await run(executor, ctx, "confirm_booking", quote_id=quote["quote_id"])
    assert body["error"]["code"] == "quote_expired"
    assert ctx.state.quote is None


async def test_emergency_stops_the_booking_flow() -> None:
    ctx = make_ctx()
    executor = ToolExecutor(build_registry())
    body = await run(executor, ctx, "check_safety", caller_safe=True, hazards=["smoke from the engine"])
    assert body["result"]["status"] == "emergency" and "911" in body["result"]["instruction"]
    assert ctx.state.stage is WorkflowStage.EMERGENCY
    body = await run(executor, ctx, "classify_service_request", description="flat tyre")
    assert body["error"]["code"] == "not_allowed_now"
    await run(executor, ctx, "check_safety", caller_safe=True)  # now away from the car and safe
    assert ctx.state.safety is SafetyStatus.SAFE


async def test_changing_location_or_service_voids_the_quote() -> None:
    ctx = make_ctx()
    executor = ToolExecutor(build_registry())
    await _ready_for_quote(executor, ctx)
    await run(executor, ctx, "generate_quote", provider_id=ctx.state.providers[0].provider_id)
    assert ctx.state.quote is not None
    await run(executor, ctx, "classify_service_request", description="actually it is a flat tire")
    assert ctx.state.quote is None and ctx.state.providers == []
    assert ctx.state.service_category is ServiceCategory.FLAT_TYRE


async def test_location_failures_never_invent_coordinates() -> None:
    ctx = make_ctx()
    executor = ToolExecutor(build_registry())
    ctx.services.geocoder = FakeGeocoder(error=True)
    body = await run(executor, ctx, "resolve_location", description="somewhere")
    assert body["error"]["code"] == "location_service_unavailable"
    ctx.services.geocoder = FakeGeocoder(candidates=[])
    body = await run(executor, ctx, "resolve_location", description="nowhere at all")
    assert body["result"]["status"] == "no_match"
    assert ctx.state.location is None
    body = await run(executor, ctx, "confirm_location", candidate_id="L1")
    assert body["error"]["code"] == "not_allowed_now"


async def test_handoff_unavailable_and_available() -> None:
    ctx = make_ctx()
    executor = ToolExecutor(build_registry())
    body = await run(executor, ctx, "request_human_handoff", reason="caller asked for a person")
    assert body["result"]["available"] is False
    ended: list[str] = []
    ctx = make_ctx(enable_human_handoff=True, human_handoff_number="+15551230000")
    ctx.request_end = ended.append
    body = await run(executor, ctx, "request_human_handoff", reason="caller asked for a person")
    assert body["result"]["available"] is True and ended == ["handoff"]


async def _ready_for_quote(executor: ToolExecutor, ctx: ToolContext) -> None:
    ctx.state.safety = SafetyStatus.SAFE
    ctx.state.service_category = ServiceCategory.BATTERY
    ctx.state.vehicle = Vehicle(make="Ford", model="Focus")
    ctx.state.location = ConfirmedLocation(label="x", latitude=42.1015, longitude=-72.5898, source="geocoded")
    body = await run(executor, ctx, "find_available_providers")
    assert body["ok"], body


# --------------------------------------------------------------------------- confirmation phrases


@pytest.mark.parametrize("text", ["Yes please", "yeah go ahead", "Sure, book it.", "OK", "that's right"])
def test_affirmative(text: str) -> None:
    assert is_affirmative(text)


@pytest.mark.parametrize("text", ["no", "wait, how much?", "not yet", "maybe", "yes... actually no", "hmm"])
def test_not_affirmative(text: str) -> None:
    assert not is_affirmative(text)


def test_cancel_phrases() -> None:
    assert asks_to_cancel("please cancel the booking")
    assert not asks_to_cancel("how long will it take?")


def test_caller_input_log_windows() -> None:
    log = CallerInputLog()
    log.add_speech("old", at=1.0)
    log.add_speech("new", at=5.0)
    log.add_key("1", at=6.0)
    assert log.speech_since(2.0) == "new"
    assert log.keys_since(7.0) == []


# --------------------------------------------------------------------------- providers and geo


def test_provider_generation_is_deterministic_and_labelled() -> None:
    settings = make_settings()
    first, second = generate_demo_providers(settings), generate_demo_providers(settings)
    assert len(first) == 120 and first == second
    assert all(p.simulated and "(simulated)" in p.name for p in first)
    radius = settings.demo_region_radius_km + 0.01
    assert all(
        haversine_km(p.latitude, p.longitude, settings.demo_region_lat, settings.demo_region_lon) <= radius
        for p in first
    )


async def test_matching_excludes_ineligible_and_ranks_best_first() -> None:
    settings = make_settings()
    catalog = ProviderCatalog(generate_demo_providers(settings))
    matcher = ProviderMatcher(catalog, None, RankingWeights.from_settings(settings), routing_candidates=50)
    now = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)  # 10:00 in Massachusetts
    lat, lon = settings.demo_region_lat, settings.demo_region_lon
    options = await matcher.find(ServiceCategory.BATTERY, lat, lon, now, limit=50)
    assert options
    ids = {o.provider_id for o in options}
    for p in catalog.providers:
        if p.provider_id in ids:
            assert p.available and ServiceCategory.BATTERY in p.services and catalog.free_capacity(p) > 0
    assert [o.score for o in options] == sorted((o.score for o in options), reverse=True)
    weights = RankingWeights.from_settings(settings)
    assert abs(weights.eta + weights.distance + weights.rating + weights.affordability - 1.0) < 1e-9
    far = await matcher.find(ServiceCategory.BATTERY, lat + 5, lon, now)  # ~550 km away
    assert far == []


def test_reservation_respects_capacity() -> None:
    catalog = ProviderCatalog(generate_demo_providers(make_settings()))
    provider = next(p for p in catalog.providers if p.available and catalog.free_capacity(p) == 1)
    assert catalog.reserve(provider.provider_id)
    assert not catalog.reserve(provider.provider_id)
    catalog.release(provider.provider_id)
    assert catalog.reserve(provider.provider_id)


def test_haversine_and_estimates() -> None:
    # Springfield MA → Boston MA: about 125 km straight line.
    assert 120 < haversine_km(42.1015, -72.5898, 42.3601, -71.0589) < 130
    road, eta = estimate_road(10.0)
    assert road == 13.0 and eta == 10 + 20


def test_provider_option_model() -> None:
    option = ProviderOption(
        provider_id="PRV-0001",
        name="x",
        distance_km=1,
        eta_minutes=12,
        eta_source="estimate",
        rating=4.5,
        estimated_price=80,
        score=0.5,
    )
    assert option.eta_source == "estimate"


async def test_nominatim_geocoder_parses_sorts_caches_and_fails_safely() -> None:
    requests: list[httpx.Request] = []
    rows = [
        {"display_name": "Far Place, Boston", "lat": "42.36", "lon": "-71.06", "addresstype": "road"},
        {"display_name": "Main St, Springfield", "lat": "42.10", "lon": "-72.59", "addresstype": "road"},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=rows)

    settings = make_settings()
    geocoder = NominatimGeocoder(settings, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    results = await geocoder.search("Main Street")
    assert [r.label for r in results] == ["Main St, Springfield", "Far Place, Boston"]  # nearest to region first
    assert results[0].candidate_id == "L1"
    await geocoder.search("  main   STREET ")  # cached (normalised)
    assert len(requests) == 1
    params = requests[0].url.params
    assert params["countrycodes"] == "us" and params["format"] == "jsonv2"

    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    broken = NominatimGeocoder(settings, client=httpx.AsyncClient(transport=httpx.MockTransport(failing)))
    with pytest.raises(GeocodingError):
        await broken.search("anything")


async def test_geocoder_retries_fast_failures_once_but_not_timeouts() -> None:
    settings = make_settings()
    calls: list[str] = []

    def flaky(request: httpx.Request) -> httpx.Response:
        calls.append("flaky")
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json=[])

    geocoder = NominatimGeocoder(settings, client=httpx.AsyncClient(transport=httpx.MockTransport(flaky)))
    assert await geocoder.search("first try fails") == [] and len(calls) == 2

    timeouts: list[str] = []

    def slow(request: httpx.Request) -> httpx.Response:
        timeouts.append("x")
        raise httpx.ReadTimeout("slow", request=request)

    stalled = NominatimGeocoder(settings, client=httpx.AsyncClient(transport=httpx.MockTransport(slow)))
    with pytest.raises(GeocodingError):
        await stalled.search("never answers")
    assert len(timeouts) == 1  # a timeout already used the time budget: no second attempt

    refused: list[str] = []

    def down(request: httpx.Request) -> httpx.Response:
        refused.append("x")
        raise httpx.ConnectError("refused", request=request)

    offline = NominatimGeocoder(settings, client=httpx.AsyncClient(transport=httpx.MockTransport(down)))
    with pytest.raises(GeocodingError):
        await offline.search("offline")
    assert len(refused) == 2


async def test_geocoder_retries_with_the_filler_removed() -> None:
    from app.services.geocoding import simplify_query

    assert simplify_query("parking lot of the Holyoke Mall in Holyoke, Massachusetts") == (
        "Holyoke Mall, Holyoke, Massachusetts"
    )
    assert simplify_query("I'm at Union Station in Springfield.") == "Union Station, Springfield"
    assert simplify_query("Main Street, Springfield") == "Main Street, Springfield"

    queries: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params["q"]
        queries.append(query)
        if not query.startswith("Union Station,"):  # like Nominatim: the sentence form finds nothing
            return httpx.Response(200, json=[])
        row = {"lat": "42.106", "lon": "-72.593", "display_name": "Union Station, Springfield", "type": "station"}
        return httpx.Response(200, json=[row])

    geocoder = NominatimGeocoder(make_settings(), client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    found = await geocoder.search("Union Station in Springfield, Massachusetts")
    assert [c.label for c in found] == ["Union Station, Springfield"]
    assert queries == ["Union Station in Springfield, Massachusetts", "Union Station, Springfield, Massachusetts"]
    assert await geocoder.search("Union Station in Springfield, Massachusetts") == found and len(queries) == 2  # cached


async def test_sms_consent_must_come_from_the_caller() -> None:
    ctx = make_ctx()
    executor = ToolExecutor(build_registry())
    await _ready_for_quote(executor, ctx)
    quote = (await run(executor, ctx, "generate_quote", provider_id=ctx.state.providers[0].provider_id))["result"]
    ctx.caller_input.add_key("1")
    await run(executor, ctx, "confirm_booking", quote_id=quote["quote_id"])
    await run(executor, ctx, "create_booking", quote_id=quote["quote_id"])
    ctx.caller_input.add_speech("No, that is all, thank you.")
    body = await run(executor, ctx, "send_sms_confirmation", caller_consented=True)
    assert body["result"]["reason"] == "caller_did_not_agree" and ctx.state.sms_consent is False
    ctx.caller_input.speech.clear()
    ctx.caller_input.add_speech("Yes please, text me.")
    body = await run(executor, ctx, "send_sms_confirmation", caller_consented=True)
    assert body["result"]["reason"] == "sms_disabled" and ctx.state.sms_consent is True


# --------------------------------------------------------------------------- Phase 12: rule tables


@pytest.mark.parametrize(
    ("args", "status"),
    [
        ({"caller_safe": True}, "safe"),
        ({"caller_safe": True, "hazards": ["flat tyre", "dark road"]}, "safe"),
        ({"caller_safe": False}, "emergency"),
        ({"caller_safe": True, "injuries": True}, "emergency"),
        ({"caller_safe": True, "in_live_traffic": True}, "emergency"),
        ({"caller_safe": True, "hazards": ["fuel leak"]}, "emergency"),
        ({"caller_safe": True, "hazards": ["small Fire under the hood"]}, "emergency"),
        ({"caller_safe": True, "hazards": ["minor collision"]}, "emergency"),
    ],
)
async def test_safety_rules(args: dict, status: str) -> None:
    ctx = make_ctx()
    body = await run(ToolExecutor(build_registry()), ctx, "check_safety", **args)
    assert body["result"]["status"] == status
    assert body["result"]["can_continue_booking"] is (status == "safe")
    expected = SafetyStatus.SAFE if status == "safe" else SafetyStatus.UNSAFE
    assert ctx.state.safety is expected


def test_quote_price_calculation() -> None:
    base = generate_demo_providers(make_settings())[0]
    provider = dataclasses.replace(base, base_price_factor=1.1, price_per_km=2.0)
    # 85 * 1.1 + 2 * 12 = 117.5 -> rounded to a multiple of 5
    assert provider.price_for(ServiceCategory.BATTERY, 12.0) == 120.0
    assert provider.price_for(ServiceCategory.TOWING, 0.0) == 130.0  # 120 * 1.1 = 132
    for service in ServiceCategory:
        near = provider.price_for(service, 1.0)
        far = provider.price_for(service, 30.0)
        assert near % 5 == 0 and far % 5 == 0
        assert near >= BASE_PRICE[service] * 1.1 - 2.5 and far > near


def test_booking_status_transitions() -> None:
    assert set(TRANSITIONS) == set(BOOKING_STATUSES)
    for source, targets in TRANSITIONS.items():
        assert targets <= set(BOOKING_STATUSES), source
    # The dispatch lifecycle is a single forward path.
    path = ["CONFIRMED", "ASSIGNED", "EN_ROUTE", "ARRIVED", "IN_PROGRESS", "COMPLETED"]
    for here, there in itertools.pairwise(path):
        assert there in TRANSITIONS[here]
        assert here not in TRANSITIONS[there], "no going backwards"
    # Terminal statuses are final; work in progress can fail but not be cancelled.
    for terminal in ("COMPLETED", "CANCELLED", "FAILED"):
        assert TRANSITIONS[terminal] == set()
    assert "CANCELLED" not in TRANSITIONS["IN_PROGRESS"]
    assert all("CANCELLED" in TRANSITIONS[s] for s in ACTIVE_STATUSES if s != "IN_PROGRESS")
