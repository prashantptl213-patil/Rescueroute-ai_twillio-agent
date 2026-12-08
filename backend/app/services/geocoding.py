"""Turning what a caller says into candidate coordinates (OpenStreetMap Nominatim).

Follows the Nominatim usage policy for the public server: at most one request
per second, an identifying User-Agent, and cached results. Results are only
*candidates*: the agent must read them back and the caller must confirm one.
A failure returns no coordinates; nothing is ever invented.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import Protocol

import httpx

from app.agent.state import LocationCandidate
from app.config import Settings
from app.services.geo import haversine_km
from app.utils.logging import get_logger

log = get_logger("app.services.geocoding")

MIN_INTERVAL_S = 1.0
CACHE_SIZE = 256
MAX_CANDIDATES = 3


class GeocodingError(Exception):
    """The geocoding service could not be reached or answered badly."""


class Geocoder(Protocol):
    async def search(self, query: str) -> list[LocationCandidate]: ...


class NominatimGeocoder:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self._base = str(settings.geocoding_base_url).rstrip("/")
        self._countries = settings.geocoding_country_codes
        lat, lon, r = settings.demo_region_lat, settings.demo_region_lon, settings.demo_region_radius_km
        self._center = (lat, lon)
        # Prefer (not restrict to) results near the demo region: ~1° latitude = 111 km.
        d_lat, d_lon = r / 111, r / 80
        self._viewbox = f"{lon - d_lon},{lat + d_lat},{lon + d_lon},{lat - d_lat}"
        self._user_agent = settings.geocoding_user_agent
        self._client = client  # created on first use: building one loads TLS certificates
        self._lock = asyncio.Lock()
        self._last_request = 0.0
        self._cache: OrderedDict[str, list[LocationCandidate]] = OrderedDict()

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=5.0, headers={"User-Agent": self._user_agent})
        return self._client

    async def search(self, query: str) -> list[LocationCandidate]:
        key = " ".join(query.lower().split())
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        async with self._lock:  # one request at a time, at most one per second
            wait = MIN_INTERVAL_S - (time.monotonic() - self._last_request)
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                response = await self._http().get(
                    self._base + "/search",
                    params={
                        "q": query,
                        "format": "jsonv2",
                        "limit": 5,
                        "countrycodes": self._countries,
                        "viewbox": self._viewbox,
                        "addressdetails": 0,
                    },
                )
            except httpx.HTTPError as exc:
                raise GeocodingError(type(exc).__name__) from exc
            finally:
                self._last_request = time.monotonic()
        if response.status_code != 200:
            raise GeocodingError(f"HTTP {response.status_code}")
        try:
            rows = response.json()
            candidates = [
                LocationCandidate(
                    candidate_id=f"L{i + 1}",
                    label=str(row["display_name"]),
                    latitude=float(row["lat"]),
                    longitude=float(row["lon"]),
                    kind=row.get("addresstype") or row.get("type"),
                    importance=float(row["importance"]) if row.get("importance") is not None else None,
                )
                for i, row in enumerate(rows)
            ]
        except (ValueError, KeyError, TypeError) as exc:
            raise GeocodingError("unexpected response") from exc
        # Nearest to the service region first, then the geocoder's own ranking.
        candidates.sort(key=lambda c: haversine_km(c.latitude, c.longitude, *self._center))
        candidates = [c.model_copy(update={"candidate_id": f"L{i + 1}"}) for i, c in enumerate(candidates)]
        candidates = candidates[:MAX_CANDIDATES]
        self._cache[key] = candidates
        if len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)
        log.info("geocoding.search", results=len(candidates))
        return candidates
