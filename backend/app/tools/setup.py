"""Builds the process-wide agent tool set (registry, executor, shared services)."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from redis.asyncio import Redis

from app.agent.state import CallStateStore
from app.config import Settings
from app.database.connection import Database
from app.database.repositories.providers import load_providers, seed_providers
from app.events.publisher import EventPublisher
from app.services.bookings import BookingStore, PgBookingStore
from app.services.dispatch import DispatchService
from app.services.geocoding import Geocoder, NominatimGeocoder
from app.services.location_link import LocationLinks
from app.services.matching import RankingWeights
from app.services.notifications import NotificationService
from app.services.providers import ProviderCatalog, generate_demo_providers
from app.services.routing import OsrmRouter, Router
from app.services.sms import SmsSender, TwilioSmsSender
from app.tools.context import ToolServices
from app.tools.definitions import build_registry
from app.tools.executor import ToolExecutor
from app.utils.logging import get_logger

log = get_logger("app.tools.setup")

SEED_LOCK = "rr:lock:provider-seed"
CATALOG_REFRESH_S = 30.0  # how often provider capacity is re-read from PostgreSQL


@dataclass
class AgentTools:
    executor: ToolExecutor
    services: ToolServices
    state_store: CallStateStore
    _refresher: asyncio.Task[None] | None = field(default=None, repr=False)

    async def aclose(self) -> None:
        if self._refresher is not None:
            self._refresher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._refresher
        for client in (self.services.geocoder, self.services.router):
            close = getattr(client, "aclose", None)
            if close is not None:
                await close()


async def load_catalog(settings: Settings, redis: Redis, database: Database) -> ProviderCatalog:
    """Providers from PostgreSQL (seeded once, under a Redis lock); generated ones if the database is down."""
    timezone = ZoneInfo(settings.demo_region_timezone)
    generated = generate_demo_providers(settings)
    try:
        async with redis.lock(SEED_LOCK, timeout=30, blocking_timeout=30):
            added = await asyncio.wait_for(seed_providers(database.sessionmaker, generated), 20)
        providers = await asyncio.wait_for(load_providers(database.sessionmaker), 10)
        log.info("providers.loaded", count=len(providers), seeded=added, source="postgres")
        return ProviderCatalog(providers, timezone=timezone)
    except Exception as exc:  # noqa: BLE001 - calls can still be answered; bookings will fail clearly
        log.error("providers.load_failed", error_type=type(exc).__name__, fallback="generated")
        return ProviderCatalog(generated, timezone=timezone)


async def _refresh_forever(catalog: ProviderCatalog, database: Database) -> None:
    while True:
        await asyncio.sleep(CATALOG_REFRESH_S)
        try:
            catalog.replace(await asyncio.wait_for(load_providers(database.sessionmaker), 10))
        except Exception as exc:  # noqa: BLE001 - keep the last good view
            log.warning("providers.refresh_failed", error_type=type(exc).__name__)


def _sms_sender(settings: Settings) -> SmsSender | None:
    if not settings.enable_sms or settings.missing_for("sms"):
        return None
    return TwilioSmsSender(settings)


async def build_agent_tools(
    settings: Settings,
    redis: Redis,
    database: Database,
    *,
    geocoder: Geocoder | None = None,
    bookings: BookingStore | None = None,
    router: Router | None = None,
    sms: SmsSender | None = None,
    refresh: bool = True,
) -> AgentTools:
    catalog = await load_catalog(settings, redis, database)
    events = EventPublisher(redis)
    bookings = bookings or PgBookingStore(database.sessionmaker)
    services = ToolServices(
        geocoder=geocoder or NominatimGeocoder(settings),
        catalog=catalog,
        bookings=bookings,
        events=events,
        dispatch=DispatchService(bookings, events) if isinstance(bookings, PgBookingStore) else None,
        notifications=None,  # set below: it needs the SMS sender
        router=router or OsrmRouter(settings),
        links=LocationLinks(
            redis, link_ttl_seconds=settings.location_link_ttl_seconds, session_ttl_seconds=settings.session_ttl_seconds
        ),
        sms=sms or _sms_sender(settings),
        weights=RankingWeights.from_settings(settings),
        routing_candidates=settings.routing_candidates,
    )
    services.notifications = NotificationService(
        database.sessionmaker, services.sms, events, redis=redis, daily_limit=settings.max_sms_per_day
    )
    if services.dispatch is not None:
        services.dispatch.listeners.append(services.notifications.notify_status)
    tools = AgentTools(
        executor=ToolExecutor(build_registry()),
        services=services,
        state_store=CallStateStore(redis, settings.session_ttl_seconds),
    )
    if refresh:
        tools._refresher = asyncio.create_task(_refresh_forever(catalog, database), name="provider_refresh")
    return tools
