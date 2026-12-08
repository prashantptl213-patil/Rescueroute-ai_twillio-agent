"""Consented GPS location sharing.

A normal phone call carries no GPS position. If the caller agrees, the agent
texts them a link to a small page. The page asks the phone's browser for its
position, and only after the caller taps "Share" does it post the position
back. The link token is random, bound to one call, expires, and can be used
only once. Shared positions are kept in Redis with the call's TTL and are
treated exactly like a geocoded candidate: read back and confirmed.
"""

from __future__ import annotations

import json
import secrets
import time

from pydantic import BaseModel
from redis.asyncio import Redis

from app.services.routing import valid_point

LINK_PREFIX = "rr:loclink:"
MAX_ACCURACY_M = 5000.0  # coarser than this is not useful for dispatch


def shared_key(call_sid: str) -> str:
    return f"rr:call:{call_sid}:shared_location"


class SharedLocation(BaseModel):
    latitude: float
    longitude: float
    accuracy_m: float
    shared_at: float


class InvalidSharedLocationError(ValueError):
    pass


class LocationLinks:
    def __init__(self, redis: Redis, *, link_ttl_seconds: int, session_ttl_seconds: int) -> None:
        self._redis = redis
        self._link_ttl = link_ttl_seconds
        self._session_ttl = session_ttl_seconds

    async def create(self, call_sid: str) -> str:
        token = secrets.token_urlsafe(18)
        await self._redis.set(LINK_PREFIX + token, call_sid, ex=self._link_ttl)
        return token

    async def call_for(self, token: str) -> str | None:
        if not token or len(token) > 64:
            return None
        value = await self._redis.get(LINK_PREFIX + token)
        return value.decode() if isinstance(value, bytes) else value

    async def submit(self, token: str, latitude: float, longitude: float, accuracy_m: float) -> str | None:
        """Store the position for the token's call; returns the call SID, or None if the link is not valid."""
        if not valid_point((latitude, longitude)) or not (0 < accuracy_m <= MAX_ACCURACY_M):
            raise InvalidSharedLocationError("position out of range")
        if not token or len(token) > 64:
            return None
        call_sid = await self._redis.getdel(LINK_PREFIX + token)  # single use
        if call_sid is None:
            return None
        call_sid = call_sid.decode() if isinstance(call_sid, bytes) else call_sid
        shared = SharedLocation(latitude=latitude, longitude=longitude, accuracy_m=accuracy_m, shared_at=time.time())
        await self._redis.set(shared_key(call_sid), shared.model_dump_json(), ex=self._session_ttl)
        return call_sid

    async def shared(self, call_sid: str) -> SharedLocation | None:
        raw = await self._redis.get(shared_key(call_sid))
        if raw is None:
            return None
        return SharedLocation.model_validate(json.loads(raw))
