"""FastAPI dependency providers.

Long-lived resources (database, Redis) are created once in the application
lifespan and stored on ``app.state``; dependencies hand them to routes so tests
can override them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.database.connection import Database
from app.voice.session_manager import CallSessionRegistry


def settings_dependency(request: Request) -> Settings:
    """The settings this app instance was created with (see ``create_app``)."""
    settings: Settings | None = getattr(request.app.state, "settings", None)
    return settings if settings is not None else get_settings()


def get_database(request: Request) -> Database:
    return request.app.state.database


def get_redis(request: Request) -> Redis:
    return request.app.state.redis


def get_call_registry(request: Request) -> CallSessionRegistry:
    return request.app.state.call_registry


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    database: Database = request.app.state.database
    async with database.sessionmaker() as session:
        yield session
