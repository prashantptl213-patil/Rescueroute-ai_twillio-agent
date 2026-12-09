"""Phase 7 live check: real geocoding (Nominatim), real routing (OSRM), the GPS link page.

    backend/.venv/Scripts/python docs/build-log/phase_07_location/location_check.py [--backend http://127.0.0.1:8000]

1. Resolves the five spoken location forms (address, landmark, city and state,
   ZIP code) plus an invalid and an out-of-area place through the real
   ``resolve_location`` tool.
2. Matches providers for a confirmed location with real OSRM routes, then with
   an unreachable routing server to show the labelled fallback.
3. If the backend is running, it creates a link token in Redis, opens the page,
   posts a position, and checks that the link is single-use.

Respects the public servers' usage policies (about a dozen requests at 1 request/s).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "backend"))

import httpx  # noqa: E402
from google.genai import types  # noqa: E402
from redis.asyncio import Redis  # noqa: E402

from app.agent.state import CallState, SafetyStatus, ServiceCategory  # noqa: E402
from app.config import Settings  # noqa: E402
from app.services.geocoding import NominatimGeocoder  # noqa: E402
from app.services.location_link import LocationLinks  # noqa: E402
from app.services.matching import ProviderMatcher, RankingWeights  # noqa: E402
from app.services.providers import ProviderCatalog, generate_demo_providers  # noqa: E402
from app.services.routing import OsrmRouter  # noqa: E402
from app.tools.context import ToolContext, ToolServices  # noqa: E402
from app.tools.definitions import build_registry  # noqa: E402
from app.tools.executor import ToolExecutor  # noqa: E402

CASES = [
    ("street address", "1600 Main Street, Springfield, Massachusetts", {"single_match", "multiple_matches"}),
    ("landmark", "Holyoke Mall", {"single_match", "multiple_matches"}),
    ("city and state", "Westfield, Massachusetts", {"single_match", "multiple_matches"}),
    ("ZIP code", "01089", {"single_match", "multiple_matches"}),
    ("invalid", "qzxv blorptown nowhere 99999", {"no_match"}),
    ("outside service area", "Times Square, New York", {"outside_service_area"}),
]


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    settings = Settings()
    results: dict[str, bool] = {}
    geocoder = NominatimGeocoder(settings)
    catalog = ProviderCatalog(generate_demo_providers(settings))
    router = OsrmRouter(settings)
    services = ToolServices(geocoder=geocoder, catalog=catalog, bookings=None, router=router)  # type: ignore[arg-type]
    ctx = ToolContext(
        settings=settings, state=CallState(call_sid="CA" + "7" * 32, safety=SafetyStatus.SAFE), services=services
    )
    executor = ToolExecutor(build_registry())

    print("1. Location resolution (real Nominatim)")
    for name, text, expected in CASES:
        outcome = await executor.execute(
            types.FunctionCall(id=name, name="resolve_location", args={"description": text}), ctx
        )
        body = outcome.response.response
        result = body.get("result") or {}
        status = result.get("status") or body.get("error", {}).get("code")
        first = (result.get("candidates") or [{}])[0]
        print(f"   {name:<22} {status:<22} {first.get('precision', ''):<7} {first.get('label', '')[:70]}")
        results[f"{name} -> {'/'.join(sorted(expected))}"] = status in expected

    print("\n2. Provider matching (real OSRM)")
    holyoke = (42.1672691, -72.641813)
    now = datetime.now(UTC)
    matcher = ProviderMatcher(catalog, router, RankingWeights.from_settings(settings), settings.routing_candidates)
    started = time.perf_counter()
    options = await matcher.find(ServiceCategory.BATTERY, *holyoke, now, limit=3)
    took = (time.perf_counter() - started) * 1000
    for o in options:
        print(
            f"   {o.provider_id} {o.name:<40} {o.eta_source:<8} {o.distance_km:>5} km  ETA {o.eta_minutes:>3} min"
            f"  ${o.estimated_price:<6} score {o.score}  {o.components}"
        )
    print(f"   routing + ranking took {took:.0f} ms ({router.requests} OSRM request(s), {router.failures} failed)")
    results["providers found with road routes"] = bool(options) and all(o.eta_source == "route" for o in options)

    dead = Settings(routing_base_url="http://127.0.0.1:9", routing_timeout_seconds=1.0)
    fallback = ProviderMatcher(catalog, OsrmRouter(dead), RankingWeights.from_settings(settings))
    started = time.perf_counter()
    estimated = await fallback.find(ServiceCategory.BATTERY, *holyoke, now, limit=3)
    print(f"   routing server down: {[o.eta_source for o in estimated]} in {(time.perf_counter() - started) * 1000:.0f} ms")
    results["routing failure falls back to labelled estimates"] = bool(estimated) and all(
        o.eta_source == "estimate" for o in estimated
    )
    await router.aclose()
    await geocoder.aclose()

    print("\n3. GPS location link (running backend)")
    try:
        async with httpx.AsyncClient(base_url=args.backend, timeout=5) as http:
            await http.get("/health")
            redis = Redis.from_url(settings.redis_url.get_secret_value())
            links = LocationLinks(redis, link_ttl_seconds=120, session_ttl_seconds=120)
            call_sid = "CA" + "8" * 32
            token = await links.create(call_sid)
            page = await http.get(f"/l/{token}")
            print(f"   GET page: {page.status_code}, CSP: {page.headers.get('content-security-policy', '')[:60]}...")
            posted = await http.post(f"/l/{token}", json={"latitude": 42.17, "longitude": -72.64, "accuracy": 18})
            reused = await http.post(f"/l/{token}", json={"latitude": 42.17, "longitude": -72.64, "accuracy": 18})
            shared = await links.shared(call_sid)
            print(f"   POST: {posted.status_code}, reuse: {reused.status_code}, stored: {shared}")
            await redis.aclose()
            results["GPS link page, single-use post, stored position"] = (
                page.status_code == 200 and posted.status_code == 204 and reused.status_code == 404 and bool(shared)
            )
    except httpx.HTTPError as exc:
        print(f"   backend not reachable ({type(exc).__name__}); skipped")

    print()
    for name, ok in results.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
