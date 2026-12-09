"""Everything a tool handler may use, for exactly one call."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.agent.confirmation import CallerInputLog
from app.agent.state import CallState
from app.config import Settings
from app.events.publisher import EventPublisher
from app.services.bookings import BookingStore
from app.services.dispatch import DispatchService
from app.services.geocoding import Geocoder
from app.services.location_link import LocationLinks
from app.services.matching import ProviderMatcher, RankingWeights
from app.services.notifications import NotificationService
from app.services.providers import ProviderCatalog
from app.services.routing import Router
from app.services.sms import SmsSender


@dataclass
class ToolServices:
    """Shared, process-wide services (stateless or internally synchronised)."""

    geocoder: Geocoder
    catalog: ProviderCatalog
    bookings: BookingStore
    events: EventPublisher | None = None
    router: Router | None = None  # road routing; None → straight-line estimates
    links: LocationLinks | None = None  # GPS location-sharing links
    sms: SmsSender | None = None  # None when SMS is disabled or not configured
    weights: RankingWeights = field(
        default_factory=lambda: RankingWeights.normalised(eta=0.40, distance=0.25, rating=0.20, affordability=0.15)
    )
    routing_candidates: int = 10
    dispatch: DispatchService | None = None  # status changes with events and notifications
    notifications: NotificationService | None = None  # SMS log, idempotency, delivery status

    @property
    def matcher(self) -> ProviderMatcher:
        return ProviderMatcher(self.catalog, self.router, self.weights, self.routing_candidates)


@dataclass
class ToolContext:
    settings: Settings
    state: CallState
    services: ToolServices
    caller_input: CallerInputLog = field(default_factory=CallerInputLog)
    # Asks the bridge to end the call after the agent's current turn (reason → exit behaviour).
    request_end: Callable[[str], None] = lambda reason: None
    # Results of completed side-effect tools, keyed by (tool, canonical arguments): replayed, never re-run.
    completed_side_effects: dict[str, dict[str, Any]] = field(default_factory=dict)
