"""Shared asynchronous Redis client."""

from __future__ import annotations

import asyncio

from redis.asyncio import Redis


def create_redis(url: str) -> Redis:
    return Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=3,
        socket_timeout=3,
        health_check_interval=30,
    )


async def ping_redis(client: Redis, limit_seconds: float = 3.0) -> None:
    """Raise if Redis does not answer ``PING`` within ``limit_seconds``."""
    if not await asyncio.wait_for(client.ping(), limit_seconds):
        raise ConnectionError("Redis PING returned a falsy response")
