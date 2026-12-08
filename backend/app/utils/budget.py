"""Daily cost budgets shared by all replicas (Redis counters per UTC day)."""

from __future__ import annotations

from datetime import UTC, datetime

from redis.asyncio import Redis

DAY_SECONDS = 86_400


async def take_daily(redis: Redis, name: str, limit: int) -> bool:
    """Count one use of ``name`` today. Returns False when today's ``limit`` is used up (0 = no limit).

    Raises on Redis errors: each caller decides whether to fail open or closed.
    """
    if limit <= 0:
        return True
    key = f"rr:budget:{name}:{datetime.now(UTC):%Y%m%d}"
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, 2 * DAY_SECONDS)
        count, _ = await pipe.execute()
    return int(count) <= limit
