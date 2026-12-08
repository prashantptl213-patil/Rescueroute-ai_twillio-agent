"""Simulated roadside-assistance providers, matching, ranking and pricing.

Every provider here is synthetic (``simulated=True``), generated
deterministically around the configured demonstration region. Nothing in this
module claims real availability or dispatch. Pricing, availability and ranking
are deterministic backend logic, never decided by the language model.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, time
from zoneinfo import ZoneInfo

from app.agent.state import ProviderOption, ServiceCategory
from app.config import Settings
from app.services.geo import estimate_road, haversine_km, offset_point

# Base call-out price per service (in the configured currency) before distance.
BASE_PRICE: dict[ServiceCategory, float] = {
    ServiceCategory.BATTERY: 85.0,
    ServiceCategory.FLAT_TYRE: 75.0,
    ServiceCategory.TOWING: 120.0,
    ServiceCategory.FUEL_DELIVERY: 60.0,
    ServiceCategory.MOBILE_MECHANIC: 110.0,
    ServiceCategory.LOCKOUT: 70.0,
    ServiceCategory.OTHER: 95.0,
}
# Ranking weights from the specification (normalised scores in [0, 1]).
WEIGHTS = {"eta": 0.40, "distance": 0.25, "rating": 0.20, "affordability": 0.15}

_NAME_PARTS = (
    ["Rapid", "Valley", "Pioneer", "Liberty", "Summit", "Bay State", "Riverside", "Keystone", "Granite", "Pine Ridge"],
    ["Roadside", "Towing", "Auto Rescue", "Motor Aid", "Road Help", "Recovery", "Auto Assist"],
)


@dataclass(frozen=True)
class Provider:
    provider_id: str
    name: str
    latitude: float
    longitude: float
    services: frozenset[ServiceCategory]
    available: bool
    rating: float
    base_price_factor: float
    price_per_km: float
    service_radius_km: float
    max_active_jobs: int
    current_active_jobs: int
    opens: time | None  # None = open 24 hours
    closes: time | None
    currency: str
    simulated: bool = True

    def open_at(self, moment: time) -> bool:
        if self.opens is None or self.closes is None:
            return True
        return self.opens <= moment < self.closes

    def price_for(self, service: ServiceCategory, road_km: float) -> float:
        price = BASE_PRICE[service] * self.base_price_factor + self.price_per_km * road_km
        return round(price / 5) * 5.0  # quote in whole multiples of 5


def generate_demo_providers(settings: Settings) -> list[Provider]:
    """A deterministic synthetic provider set (same region and count → same providers)."""
    seed = f"{settings.demo_region_lat:.4f},{settings.demo_region_lon:.4f},{settings.demo_provider_count}"
    rng = random.Random(seed)  # noqa: S311 - reproducible demo data, not security
    categories = list(ServiceCategory)
    providers = []
    for i in range(settings.demo_provider_count):
        # sqrt keeps the density uniform over the disc
        distance = settings.demo_region_radius_km * rng.random() ** 0.5
        lat, lon = offset_point(settings.demo_region_lat, settings.demo_region_lon, distance, rng.uniform(0, 360))
        services = {c for c in categories if rng.random() < 0.55} | {rng.choice(categories)}
        max_jobs = rng.randint(1, 4)
        hours = rng.random() < 0.6
        providers.append(
            Provider(
                provider_id=f"PRV-{i + 1:04d}",
                name=f"{rng.choice(_NAME_PARTS[0])} {rng.choice(_NAME_PARTS[1])} (simulated)",
                latitude=round(lat, 6),
                longitude=round(lon, 6),
                services=frozenset(services),
                available=rng.random() < 0.85,
                rating=round(rng.uniform(3.4, 5.0), 1),
                base_price_factor=round(rng.uniform(0.85, 1.25), 2),
                price_per_km=round(rng.uniform(1.5, 3.5), 2),
                service_radius_km=float(rng.choice([15, 20, 25, 30, 40])),
                max_active_jobs=max_jobs,
                current_active_jobs=rng.randint(0, max_jobs),
                opens=None if hours else time(7, 0),
                closes=None if hours else time(20, 0),
                currency=settings.currency,
            )
        )
    return providers


@dataclass
class ProviderCatalog:
    providers: list[Provider]
    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo("America/New_York"))
    _reserved: dict[str, int] = field(default_factory=dict)  # provider_id → jobs reserved by bookings here

    def replace(self, providers: list[Provider]) -> None:
        """Swap in a fresh snapshot (capacity from the database); local reservations are now included in it."""
        self.providers = providers
        self._reserved.clear()

    def get(self, provider_id: str) -> Provider | None:
        return next((p for p in self.providers if p.provider_id == provider_id), None)

    def free_capacity(self, provider: Provider) -> int:
        return provider.max_active_jobs - provider.current_active_jobs - self._reserved.get(provider.provider_id, 0)

    def reserve(self, provider_id: str) -> bool:
        provider = self.get(provider_id)
        if provider is None or not provider.available or self.free_capacity(provider) <= 0:
            return False
        self._reserved[provider_id] = self._reserved.get(provider_id, 0) + 1
        return True

    def release(self, provider_id: str) -> None:
        if self._reserved.get(provider_id, 0) > 0:
            self._reserved[provider_id] -= 1

    def eligible(self, provider: Provider, service: ServiceCategory, lat: float, lon: float, now: datetime) -> bool:
        return (
            service in provider.services
            and provider.available
            and self.free_capacity(provider) > 0
            and provider.open_at(now.astimezone(self.timezone).time())
            and haversine_km(provider.latitude, provider.longitude, lat, lon) <= provider.service_radius_km
        )

    def find(
        self, service: ServiceCategory, lat: float, lon: float, now: datetime, limit: int = 3
    ) -> list[ProviderOption]:
        """Eligible providers ranked by the weighted score (best first)."""
        candidates = []
        for p in self.providers:
            if not self.eligible(p, service, lat, lon, now):
                continue
            straight = haversine_km(p.latitude, p.longitude, lat, lon)
            road_km, eta = estimate_road(straight)
            candidates.append((p, road_km, eta, p.price_for(service, road_km)))
        if not candidates:
            return []
        etas = [c[2] for c in candidates]
        dists = [c[1] for c in candidates]
        prices = [c[3] for c in candidates]

        def lower_is_better(value: float, values: list[float]) -> float:
            lo, hi = min(values), max(values)
            return 1.0 if hi == lo else (hi - value) / (hi - lo)

        options = []
        for p, road_km, eta, price in candidates:
            score = (
                WEIGHTS["eta"] * lower_is_better(eta, etas)
                + WEIGHTS["distance"] * lower_is_better(road_km, dists)
                + WEIGHTS["rating"] * (p.rating - 1) / 4  # 1-5 stars -> 0-1
                + WEIGHTS["affordability"] * lower_is_better(price, prices)
            )
            options.append(
                ProviderOption(
                    provider_id=p.provider_id,
                    name=p.name,
                    distance_km=road_km,
                    eta_minutes=eta,
                    eta_source="estimate",
                    rating=p.rating,
                    estimated_price=price,
                    score=round(score, 4),
                )
            )
        options.sort(key=lambda o: (-o.score, o.eta_minutes, o.provider_id))
        return options[:limit]
