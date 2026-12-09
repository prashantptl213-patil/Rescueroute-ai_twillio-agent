"""Asynchronous SQLAlchemy engine and session factory (asyncpg driver)."""

from __future__ import annotations

import asyncio
import time

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.utils.logging import get_logger

log = get_logger("app.database")


def _log_slow_queries(engine: AsyncEngine, threshold_ms: float) -> None:
    """Log statements slower than ``threshold_ms``.

    Only the SQL text is logged. It holds placeholders, never parameter values.
    """

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _start(conn, cursor, statement, parameters, context, executemany):  # type: ignore[no-untyped-def]
        conn.info.setdefault("query_started", []).append(time.perf_counter())

    @event.listens_for(engine.sync_engine, "after_cursor_execute")
    def _end(conn, cursor, statement, parameters, context, executemany):  # type: ignore[no-untyped-def]
        started = conn.info.get("query_started")
        if not started:
            return
        elapsed_ms = (time.perf_counter() - started.pop()) * 1000
        if elapsed_ms >= threshold_ms:
            log.warning("db.slow_query", duration_ms=round(elapsed_ms, 1), statement=" ".join(statement.split())[:160])


class Database:
    """Owns the engine for the lifetime of the application."""

    def __init__(self, url: str, *, echo: bool = False, slow_query_ms: float = 250.0) -> None:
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
        _log_slow_queries(self.engine, slow_query_ms)

    async def ping(self, limit_seconds: float = 3.0) -> None:
        """Raise if the database cannot answer ``SELECT 1`` within ``limit_seconds``."""

        async def _probe() -> None:
            async with self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))

        await asyncio.wait_for(_probe(), limit_seconds)

    async def dispose(self) -> None:
        await self.engine.dispose()
