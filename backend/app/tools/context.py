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
from app.services.geocoding import Geocoder
from app.services.providers import ProviderCatalog


@dataclass
class ToolServices:
    """Shared, process-wide services (stateless or internally synchronised)."""

    geocoder: Geocoder
    catalog: ProviderCatalog
    bookings: BookingStore
    events: EventPublisher | None = None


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
