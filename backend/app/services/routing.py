"""Road distance and driving time from providers to the caller (OSRM).

One OSRM ``table`` request routes many providers to one destination. Results
are cached. After a failure the router stays off for a short cool-down, so a
slow or unreachable routing server does not slow down every search. Whenever
a route is missing, callers fall back to a clearly labelled straight-line
estimate. Durations come from the road network *without* live traffic, so
every arrival time remains an estimate.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Protocol

import httpx

from app.config import Settings
from app.utils.logging import get_logger

log = get_logger("app.services.routing")

CACHE_SIZE = 2048
COOL_DOWN_S = 60.0
MAX_SOURCES = 50

Point = tuple[float, float]  # (latitude, longitude)


@dataclass(frozen=True)
class Route:
    distance_km: float
    duration_min: float


class Router(Protocol):
    async def table(self, sources: list[Point], destination: Point) -> list[Route | None]:
        """One route (or None if unavailable) per source, in order."""
        ...


def _key(a: Point, b: Point) -> tuple[float, float, float, float]:
    # ~1 m precision: identical requests within a call hit the cache.
    return (round(a[0], 5), round(a[1], 5), round(b[0], 5), round(b[1], 5))


def valid_point(point: Point) -> bool:
    lat, lon = point
    return math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180


class OsrmRouter:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self._base = str(settings.routing_base_url).rstrip("/")
        self._timeout = settings.routing_timeout_seconds
        self._user_agent = settings.geocoding_user_agent
        self._client = client
        self._cache: OrderedDict[tuple[float, float, float, float], Route | None] = OrderedDict()
        self._disabled_until = 0.0
        self._semaphore = asyncio.Semaphore(2)  # be gentle with shared routing servers
        self.requests = 0
        self.failures = 0

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout, headers={"User-Agent": self._user_agent})
        return self._client

    @property
    def available(self) -> bool:
        return time.monotonic() >= self._disabled_until

    async def table(self, sources: list[Point], destination: Point) -> list[Route | None]:
        results: list[Route | None] = [None] * len(sources)
        missing: list[int] = []
        for i, source in enumerate(sources):
            key = _key(source, destination)
            if key in self._cache:
                self._cache.move_to_end(key)
                results[i] = self._cache[key]
            elif valid_point(source):
                missing.append(i)
        if not missing or not valid_point(destination) or not self.available:
            return results
        for start in range(0, len(missing), MAX_SOURCES):
            batch = missing[start : start + MAX_SOURCES]
            routes = await self._request([sources[i] for i in batch], destination)
            if routes is None:
                break  # failed: the rest stay None (estimates)
            for i, route in zip(batch, routes, strict=True):
                results[i] = route
                self._cache[_key(sources[i], destination)] = route
                if len(self._cache) > CACHE_SIZE:
                    self._cache.popitem(last=False)
        return results

    async def _request(self, sources: list[Point], destination: Point) -> list[Route | None] | None:
        coords = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in [*sources, destination])
        params = {
            "sources": ";".join(str(i) for i in range(len(sources))),
            "destinations": str(len(sources)),
            "annotations": "duration,distance",
        }
        started = time.perf_counter()
        self.requests += 1
        try:
            async with self._semaphore:
                response = await asyncio.wait_for(
                    self._http().get(f"{self._base}/table/v1/driving/{coords}", params=params), self._timeout
                )
            if response.status_code != 200:
                raise ValueError(f"HTTP {response.status_code}")
            body = response.json()
            if body.get("code") != "Ok":
                raise ValueError(f"OSRM {body.get('code')}")
            durations, distances = body["durations"], body["distances"]
            routes: list[Route | None] = []
            for i in range(len(sources)):
                duration, distance = durations[i][0], distances[i][0]
                if duration is None or distance is None:  # no road connection
                    routes.append(None)
                else:
                    routes.append(
                        Route(distance_km=round(float(distance) / 1000, 1), duration_min=float(duration) / 60)
                    )
        except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, IndexError) as exc:
            self.failures += 1
            self._disabled_until = time.monotonic() + COOL_DOWN_S
            log.warning("routing.failed", error_type=type(exc).__name__, sources=len(sources), cool_down_s=COOL_DOWN_S)
            return None
        log.info(
            "routing.table",
            sources=len(sources),
            routed=sum(r is not None for r in routes),
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        return routes
