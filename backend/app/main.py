"""FastAPI application factory and lifespan.

Run with ``uvicorn app.main:create_app --factory`` so importing this module has
no side effects (tests build apps with explicit settings).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.ai.copilot import Copilot, CopilotTools
from app.ai.provider import LLMProvider, build_provider
from app.ai.review import CallReviewer
from app.api.router import api_router
from app.config import Settings, get_settings
from app.database.connection import Database
from app.events.publisher import EventPublisher
from app.exceptions.handlers import register_exception_handlers
from app.memory.redis_client import create_redis
from app.middleware.request_context import RequestContextMiddleware
from app.middleware.security_headers import SecurityHeadersMiddleware
from app.services.bookings import PgBookingStore
from app.services.dispatch import DispatchService, DispatchSimulator
from app.services.geocoding import Geocoder
from app.services.retention import RetentionService, RetentionTask
from app.services.routing import Router
from app.tools.setup import build_agent_tools
from app.utils.logging import configure_logging, get_logger
from app.voice.call_bridge import LiveSessionFactory
from app.voice.call_control import CallRedirector, redirect_call
from app.voice.gemini_live import GeminiLiveError, GeminiLiveSession, create_client
from app.voice.session_manager import CallSessionRegistry

log = get_logger("app.main")


def default_live_factory(settings: Settings) -> LiveSessionFactory:
    """One shared SDK client; one Gemini Live session per call."""
    client = create_client(settings) if settings.google_api_key else None

    def factory(config):  # type: ignore[no-untyped-def]
        if client is None:
            raise GeminiLiveError("GOOGLE_API_KEY is not configured")
        return GeminiLiveSession(client, settings.gemini_live_model, config)

    return factory


def create_app(
    settings: Settings | None = None,
    *,
    live_factory: LiveSessionFactory | None = None,
    call_redirector: CallRedirector | None = None,
    geocoder: Geocoder | None = None,
    router: Router | None = None,
    enable_tools: bool = True,
    ai_provider: LLMProvider | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json_output=settings.app_env != "development")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Clients connect lazily, so the API still starts (and /health/ready
        # reports the problem) if PostgreSQL or Redis is briefly unavailable.
        app.state.database = Database(settings.database_url.get_secret_value(), slow_query_ms=settings.slow_query_ms)
        app.state.redis = create_redis(settings.redis_url.get_secret_value())
        app.state.call_registry = CallSessionRegistry(settings.max_concurrent_calls)
        if getattr(app.state, "live_factory", None) is None:
            app.state.live_factory = default_live_factory(settings)
        app.state.events = EventPublisher(app.state.redis)
        app.state.pending_archives = set()
        app.state.tools = (
            await build_agent_tools(settings, app.state.redis, app.state.database, geocoder=geocoder, router=router)
            if enable_tools
            else None
        )
        app.state.dispatch = (
            app.state.tools.services.dispatch
            if app.state.tools is not None and app.state.tools.services.dispatch is not None
            else DispatchService(PgBookingStore(app.state.database.sessionmaker), app.state.events)
        )
        app.state.notifications = app.state.tools.services.notifications if app.state.tools is not None else None
        # Text AI (copilot and call reviews): Claude or Gemini, whichever is configured; off without a key.
        app.state.ai_provider = ai_provider if ai_provider is not None else build_provider(settings)
        app.state.call_reviewer = (
            CallReviewer(app.state.ai_provider, app.state.database.sessionmaker, app.state.events)
            if app.state.ai_provider is not None and settings.enable_call_review
            else None
        )
        app.state.copilot = (
            Copilot(
                app.state.ai_provider,
                CopilotTools(app.state.database.sessionmaker, app.state.dispatch),
                max_steps=settings.copilot_max_steps,
            )
            if app.state.ai_provider is not None and settings.enable_copilot
            else None
        )
        app.state.dispatch_simulator = None
        if settings.dispatch_simulation:
            app.state.dispatch_simulator = DispatchSimulator(
                settings, app.state.database.sessionmaker, app.state.dispatch, app.state.redis
            )
            app.state.dispatch_simulator.start()
        app.state.retention = None
        if settings.data_retention_days > 0:
            app.state.retention = RetentionTask(
                RetentionService(app.state.database.sessionmaker, app.state.redis, settings.data_retention_days),
                app.state.redis,
            )
            app.state.retention.start()
        log.info(
            "app.startup",
            environment=settings.app_env,
            version=settings.app_version,
            demo_mode=settings.demo_mode,
            gemini_model=settings.gemini_live_model,
            ai_provider=app.state.ai_provider.name if app.state.ai_provider else None,
            features={k: v["configured"] for k, v in settings.feature_report().items()},
        )
        try:
            yield
        finally:
            # End live calls first so callers hear a message instead of dead air.
            await app.state.call_registry.shutdown()
            if app.state.dispatch_simulator is not None:
                await app.state.dispatch_simulator.aclose()
            if app.state.retention is not None:
                await app.state.retention.aclose()
            if app.state.pending_archives:  # let finished calls reach PostgreSQL first
                await asyncio.wait(app.state.pending_archives, timeout=15)
            if app.state.call_reviewer is not None:
                await app.state.call_reviewer.aclose()
            if app.state.tools is not None:
                await app.state.tools.aclose()
            await app.state.redis.aclose()
            await app.state.database.dispose()
            log.info("app.shutdown")

    app = FastAPI(
        title="RescueRoute AI",
        version=settings.app_version,
        lifespan=lifespan,
        # Interactive docs are useful locally but are an information leak in production.
        docs_url=None if settings.app_env == "production" else "/docs",
        redoc_url=None,
        openapi_url=None if settings.app_env == "production" else "/openapi.json",
    )
    app.state.settings = settings
    # Tests inject a fake Gemini and a recording redirector here.
    app.state.live_factory = live_factory
    app.state.call_redirector = call_redirector or redirect_call
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.frontend_origin.split(",") if o.strip()],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID", "Last-Event-ID"],
    )
    app.add_middleware(
        SecurityHeadersMiddleware,
        hsts=settings.public_base_url is not None and settings.public_base_url.scheme == "https",
    )
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)
    app.include_router(api_router)
    return app
