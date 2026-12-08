"""FastAPI application factory and lifespan.

Run with ``uvicorn app.main:create_app --factory`` so importing this module has
no side effects (tests build apps with explicit settings).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.config import Settings, get_settings
from app.database.connection import Database
from app.exceptions.handlers import register_exception_handlers
from app.memory.redis_client import create_redis
from app.middleware.request_context import RequestContextMiddleware
from app.utils.logging import configure_logging, get_logger

log = get_logger("app.main")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json_output=settings.app_env != "development")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Clients connect lazily, so the API still starts (and /health/ready
        # reports the problem) if PostgreSQL or Redis is briefly unavailable.
        app.state.database = Database(settings.database_url.get_secret_value())
        app.state.redis = create_redis(settings.redis_url.get_secret_value())
        log.info(
            "app.startup",
            environment=settings.app_env,
            version=settings.app_version,
            demo_mode=settings.demo_mode,
            gemini_model=settings.gemini_live_model,
            features={k: v["configured"] for k, v in settings.feature_report().items()},
        )
        try:
            yield
        finally:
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
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.frontend_origin.split(",") if o.strip()],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    )
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)
    app.include_router(api_router)
    return app
