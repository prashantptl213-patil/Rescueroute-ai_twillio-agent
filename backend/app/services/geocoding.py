"""Turning what a caller says into candidate coordinates (OpenStreetMap Nominatim).

Follows the Nominatim usage policy for the public server: at most one request
per second, an identifying User-Agent, and cached results. Results are only
*candidates*: the agent must read them back and the caller must confirm one.
A failure returns no coordinates; nothing is ever invented.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict
from typing import Protocol

import httpx

from app.agent.state import LocationCandidate
from app.config import Settings
from app.services.geo import haversine_km
from app.services.routing import valid_point
from app.utils.logging import get_logger

log = get_logger("app.services.geocoding")

MIN_INTERVAL_S = 1.0
RETRY_ATTEMPTS = 2
RETRY_STATUSES = frozenset({429, 502, 503, 504})
CACHE_SIZE = 256
MAX_CANDIDATES = 3
# A US ZIP code (optionally ZIP+4) or a short alphanumeric postcode, said on its own.
_POSTCODE = re.compile(r"^\s*(\d{5}(?:-\d{4})?)\s*$")
# Nominatim address types that describe an area rather than a point a provider can drive to.
AREA_KINDS = frozenset(
    {
        "city", "town", "village", "hamlet", "suburb", "quarter", "neighbourhood", "borough",
        "county", "state", "region", "country", "postcode", "municipality", "administrative", "district",
    }
)  # fmt: skip
STREET_KINDS = frozenset({"road", "street", "highway", "motorway", "trunk", "primary", "secondary", "tertiary"})


def precision_of(kind: str | None) -> str:
    if kind in AREA_KINDS:
        return "area"
    if kind in STREET_KINDS:
        return "street"
    return "exact"


class GeocodingError(Exception):
    """The geocoding service could not be reached or answered badly."""


class Geocoder(Protocol):
    async def search(self, query: str) -> list[LocationCandidate]: ...
    async def reverse(self, latitude: float, longitude: float) -> str | None: ...


_LEADING_FILLER = re.compile(
    r"^\s*(?:(?:i'?m|i am|we'?re|we are|my car is|the car is)\s+)?(?:(?:stuck|parked|stranded|broken down)\s+)?"
    r"(?:(?:at|in|on|near|by|outside|behind|next to|in front of|across from|opposite)\s+)?(?:the\s+)?"
    r"(?:(?:parking (?:lot|garage|area)|car park|entrance|exit|front|back|side|corner)\s+(?:of|at|for)\s+(?:the\s+)?)?",
    re.IGNORECASE,
)


def simplify_query(query: str) -> str:
    """Drop the sentence around a place name.

    Example: "I'm in the parking lot of the Holyoke Mall in Holyoke, MA." becomes "Holyoke Mall, Holyoke, MA".
    """
    text = _LEADING_FILLER.sub("", query.strip().rstrip(".!?"))
    text = re.sub(r"\s+(?:in|at|near|by)\s+", ", ", text, flags=re.IGNORECASE)
    return re.sub(r"\s*,\s*(,\s*)+", ", ", text).strip(" ,")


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

    async def _get(self, path: str, params: dict[str, str | int]) -> httpx.Response:
        # A search is a read, so one retry is safe. Only fast failures are retried: a timed-out
        # request already used most of the tool's time budget, and a second one would overrun it.
        for attempt in range(1, RETRY_ATTEMPTS + 1):
            async with self._lock:  # one request at a time, at most one per second (also the backoff)
                wait = MIN_INTERVAL_S - (time.monotonic() - self._last_request)
                if wait > 0:
                    await asyncio.sleep(wait)
                try:
                    response = await self._http().get(self._base + path, params=params)
                except (httpx.ConnectError, httpx.RemoteProtocolError) as exc:
                    if attempt < RETRY_ATTEMPTS:
                        log.info("geocode.retry", reason=type(exc).__name__)
                        continue
                    raise GeocodingError(type(exc).__name__) from exc
                except httpx.HTTPError as exc:
                    raise GeocodingError(type(exc).__name__) from exc
                finally:
                    self._last_request = time.monotonic()
            if response.status_code in RETRY_STATUSES and attempt < RETRY_ATTEMPTS:
                log.info("geocode.retry", reason=f"HTTP {response.status_code}")
                continue
            if response.status_code != 200:
                raise GeocodingError(f"HTTP {response.status_code}")
            return response
        raise AssertionError("unreachable")  # pragma: no cover

    async def search(self, query: str) -> list[LocationCandidate]:
        key = " ".join(query.lower().split())
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        candidates = await self._search_once(query)
        if not candidates:
            # Callers describe places in sentences ("the parking lot of the Holyoke Mall in Holyoke"),
            # which free-text search often misses; try once more with the filler removed.
            simpler = simplify_query(query)
            if simpler and simpler.lower() != key:
                log.info("geocoding.simplified_retry")
                candidates = await self._search_once(simpler)
        self._cache[key] = candidates
        if len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)
        return candidates

    async def _search_once(self, query: str) -> list[LocationCandidate]:
        params: dict[str, str | int] = {
            "format": "jsonv2",
            "limit": 5,
            "countrycodes": self._countries,
            "viewbox": self._viewbox,
            "addressdetails": 0,
        }
        postcode = _POSTCODE.match(query)
        if postcode:  # structured search: free text "01040" also matches house numbers and roads
            params["postalcode"] = postcode.group(1)
        else:
            params["q"] = query
        response = await self._get("/search", params)
        candidates = []
        try:
            for row in response.json():
                lat, lon = float(row["lat"]), float(row["lon"])
                if not valid_point((lat, lon)):
                    continue  # never pass on coordinates that cannot be real
                kind = row.get("addresstype") or row.get("type")
                candidates.append(
                    LocationCandidate(
                        candidate_id="L0",
                        label=str(row["display_name"]),
                        latitude=lat,
                        longitude=lon,
                        kind=kind,
                        importance=float(row["importance"]) if row.get("importance") is not None else None,
                        precision="area" if postcode else precision_of(kind),
                        distance_from_region_km=round(haversine_km(lat, lon, *self._center), 1),
                    )
                )
        except (ValueError, KeyError, TypeError) as exc:
            raise GeocodingError("unexpected response") from exc
        # Nearest to the service region first, then the geocoder's own ranking.
        candidates.sort(key=lambda c: c.distance_from_region_km or 0.0)
        candidates = [c.model_copy(update={"candidate_id": f"L{i + 1}"}) for i, c in enumerate(candidates)]
        candidates = candidates[:MAX_CANDIDATES]
        log.info("geocoding.search", results=len(candidates))
        return candidates

    async def reverse(self, latitude: float, longitude: float) -> str | None:
        """A readable address near a point, or None if there is none."""
        if not valid_point((latitude, longitude)):
            return None
        response = await self._get(
            "/reverse", {"lat": f"{latitude:.6f}", "lon": f"{longitude:.6f}", "format": "jsonv2", "zoom": 17}
        )
        try:
            body = response.json()
        except ValueError as exc:
            raise GeocodingError("unexpected response") from exc
        label = body.get("display_name") if isinstance(body, dict) else None
        return str(label) if label else None
