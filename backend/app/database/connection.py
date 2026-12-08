"""Asynchronous SQLAlchemy engine and session factory (asyncpg driver)."""

from __future__ import annotations

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine


class Database:
    """Owns the engine for the lifetime of the application."""

    def __init__(self, url: str, *, echo: bool = False) -> None:
        self.engine: AsyncEngine = create_async_engine(
            url,
            echo=echo,
            pool_pre_ping=True,
            pool_size=10,
            max_overflow=10,
            pool_timeout=10,
            # asyncpg connect timeout: fail fast instead of stalling a call.
            connect_args={"timeout": 5},
        )
        self.sessionmaker = async_sessionmaker(self.engine, expire_on_commit=False, class_=AsyncSession)

    async def ping(self, limit_seconds: float = 3.0) -> None:
        """Raise if the database cannot answer ``SELECT 1`` within ``limit_seconds``."""

        async def _probe() -> None:
            async with self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))

        await asyncio.wait_for(_probe(), limit_seconds)

    async def dispose(self) -> None:
        await self.engine.dispose()
