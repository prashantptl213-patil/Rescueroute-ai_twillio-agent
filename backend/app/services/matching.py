"""Provider matching and ranking.

1. Filter: service offered, available, open now, free capacity, valid
   coordinates, caller inside the provider's service radius (Haversine).
2. Route: the nearest ``ROUTING_CANDIDATES`` eligible providers get a road
   route (one OSRM table request). Without a route, a labelled straight-line
   estimate is used instead.
3. Rank with the configurable weighted score:

       score = w_eta·S_eta + w_distance·S_distance + w_rating·S_rating + w_affordability·S_affordability

   Every component is normalised to [0, 1] (1 = best) against *fixed* bounds,
   not against the other candidates. A provider's score is therefore the
   same whichever other providers happen to be eligible, and a single
   candidate does not automatically score 1.0. Weights are normalised to sum
   to 1, so the score is also in [0, 1].
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from app.agent.state import ProviderOption, ServiceCategory
from app.config import Settings
from app.services.geo import DISPATCH_MINUTES, estimate_road, haversine_km
from app.services.providers import BASE_PRICE, Provider, ProviderCatalog
from app.services.routing import Route, Router

# Normalisation bounds. At or beyond the "worst" bound a component scores 0.
ETA_WORST_MINUTES = 90.0
DISTANCE_WORST_KM = 60.0
RATING_MIN, RATING_MAX = 1.0, 5.0
# Affordability relative to the service's base price: 0.5 x base or cheaper scores 1, 2.5 x base or more scores 0.
PRICE_BEST_FACTOR, PRICE_WORST_FACTOR = 0.5, 2.5


@dataclass(frozen=True)
class RankingWeights:
    eta: float
    distance: float
    rating: float
    affordability: float

    @classmethod
    def from_settings(cls, settings: Settings) -> RankingWeights:
        return cls.normalised(**settings.ranking_weights)

    @classmethod
    def normalised(cls, **weights: float) -> RankingWeights:
        total = sum(weights.values())
        if total <= 0 or any(w < 0 for w in weights.values()):
            raise ValueError("ranking weights must be non-negative and not all zero")
        return cls(**{k: v / total for k, v in weights.items()})


def _clamp(x: float) -> float:
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def lower_is_better(value: float, best: float, worst: float) -> float:
    return _clamp((worst - value) / (worst - best))


def component_scores(
    *, eta_minutes: float, distance_km: float, rating: float, price: float, service: ServiceCategory
) -> dict[str, float]:
    base = BASE_PRICE[service]
    return {
        "eta": lower_is_better(eta_minutes, DISPATCH_MINUTES, ETA_WORST_MINUTES),
        "distance": lower_is_better(distance_km, 0.0, DISTANCE_WORST_KM),
        "rating": _clamp((rating - RATING_MIN) / (RATING_MAX - RATING_MIN)),
        "affordability": lower_is_better(price, PRICE_BEST_FACTOR * base, PRICE_WORST_FACTOR * base),
    }


def weighted_score(components: dict[str, float], weights: RankingWeights) -> float:
    return (
        weights.eta * components["eta"]
        + weights.distance * components["distance"]
        + weights.rating * components["rating"]
        + weights.affordability * components["affordability"]
    )


def route_or_estimate(route: Route | None, straight_km: float) -> tuple[float, int, str]:
    """(road km, ETA minutes including dispatch, source) for one provider."""
    if route is None:
        road_km, eta = estimate_road(straight_km)
        return road_km, eta, "estimate"
    return route.distance_km, DISPATCH_MINUTES + math.ceil(route.duration_min), "route"


def build_option(
    provider: Provider,
    service: ServiceCategory,
    straight_km: float,
    route: Route | None,
    weights: RankingWeights,
) -> ProviderOption:
    road_km, eta, source = route_or_estimate(route, straight_km)
    price = provider.price_for(service, road_km)
    components = component_scores(
        eta_minutes=eta, distance_km=road_km, rating=provider.rating, price=price, service=service
    )
    return ProviderOption(
        provider_id=provider.provider_id,
        name=provider.name,
        distance_km=road_km,
        eta_minutes=eta,
        eta_source=source,
        rating=provider.rating,
        estimated_price=price,
        score=round(weighted_score(components, weights), 4),
        components={k: round(v, 4) for k, v in components.items()},
    )


@dataclass
class ProviderMatcher:
    catalog: ProviderCatalog
    router: Router | None
    weights: RankingWeights
    routing_candidates: int = 10

    async def find(
        self, service: ServiceCategory, lat: float, lon: float, now: datetime, limit: int = 3
    ) -> list[ProviderOption]:
        """Eligible providers ranked best first (at most ``limit``)."""
        nearest = self.catalog.candidates(service, lat, lon, now)[: self.routing_candidates]
        if not nearest:
            return []
        routes: list[Route | None] = [None] * len(nearest)
        if self.router is not None:
            routes = await self.router.table([(p.latitude, p.longitude) for p, _ in nearest], (lat, lon))
        options = [
            build_option(p, service, straight, route, self.weights)
            for (p, straight), route in zip(nearest, routes, strict=True)
        ]
        options.sort(key=lambda o: (-o.score, o.eta_minutes, o.provider_id))
        return options[:limit]

    async def refresh(self, option: ProviderOption, service: ServiceCategory, lat: float, lon: float) -> ProviderOption:
        """Re-route one provider (for example after the routing service has recovered)."""
        provider = self.catalog.get(option.provider_id)
        if provider is None or self.router is None or option.eta_source == "route":
            return option
        straight = haversine_km(provider.latitude, provider.longitude, lat, lon)
        (route,) = await self.router.table([(provider.latitude, provider.longitude)], (lat, lon))
        if route is None:
            return option
        return build_option(provider, service, straight, route, self.weights)
