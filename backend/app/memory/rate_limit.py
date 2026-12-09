"""Fixed-window rate limiting in Redis (shared by every backend process)."""

from __future__ import annotations

import hashlib
import hmac
import time

from redis.asyncio import Redis


class RateLimiter:
    def __init__(self, redis: Redis, *, prefix: str, limit: int, window_seconds: int, pepper: bytes) -> None:
        self._redis = redis
        self._pepper = pepper
        self._prefix = prefix
        self.limit = limit
        self.window = window_seconds

    def _key(self, identity: str) -> str:
        # Identities (phone numbers, IPs) are keyed-hashed: Redis never holds them in clear text, and the
        # small space of phone numbers cannot be brute-forced back without the server secret.
        digest = hmac.new(self._pepper, identity.encode(), hashlib.sha256).hexdigest()[:24]
        return f"rr:rl:{self._prefix}:{digest}:{int(time.time() // self.window)}"

    async def hit(self, identity: str) -> bool:
        """Count one request. Returns False when the identity is over the limit in this window."""
        key = self._key(identity)
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, self.window + 5)
            count, _ = await pipe.execute()
        return int(count) <= self.limit
