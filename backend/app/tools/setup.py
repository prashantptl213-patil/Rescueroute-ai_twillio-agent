"""Builds the process-wide agent tool set (registry, executor, shared services)."""

from __future__ import annotations

from dataclasses import dataclass
from zoneinfo import ZoneInfo

from redis.asyncio import Redis

from app.agent.state import CallStateStore
from app.config import Settings
from app.services.bookings import BookingStore
from app.services.geocoding import Geocoder, NominatimGeocoder
from app.services.providers import ProviderCatalog, generate_demo_providers
from app.tools.context import ToolServices
from app.tools.definitions import build_registry
from app.tools.executor import ToolExecutor


@dataclass
class AgentTools:
    executor: ToolExecutor
    services: ToolServices
    state_store: CallStateStore

    async def aclose(self) -> None:
        close = getattr(self.services.geocoder, "aclose", None)
        if close is not None:
            await close()


def build_agent_tools(settings: Settings, redis: Redis, *, geocoder: Geocoder | None = None) -> AgentTools:
    catalog = ProviderCatalog(generate_demo_providers(settings), timezone=ZoneInfo(settings.demo_region_timezone))
    services = ToolServices(
        geocoder=geocoder or NominatimGeocoder(settings),
        catalog=catalog,
        bookings=BookingStore(redis),
    )
    return AgentTools(
        executor=ToolExecutor(build_registry()),
        services=services,
        state_store=CallStateStore(redis, settings.session_ttl_seconds),
    )
