"""Real-time operational events for the dashboard (Redis).

Each event goes to a pub/sub channel (live listeners) and to a capped stream
(so a dashboard that connects late, or reconnects, can catch up). Publishing
never raises into the caller: an event lost to a Redis hiccup must not break
a phone call.

Events carry no personal data beyond what the dashboard shows anyway (masked
caller number, booking reference).
"""

from __future__ import annotations

import json
import time
from typing import Any

from redis.asyncio import Redis

from app.utils.logging import get_logger

log = get_logger("app.events")

EVENTS_CHANNEL = "rr:events"
EVENTS_STREAM = "rr:events:stream"
STREAM_MAXLEN = 2000


class EventPublisher:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def publish(self, kind: str, **data: Any) -> None:
        event = {"type": kind, "ts": round(time.time(), 3), **data}
        payload = json.dumps(event, default=str)
        try:
            async with self._redis.pipeline(transaction=False) as pipe:
                pipe.publish(EVENTS_CHANNEL, payload)
                pipe.xadd(EVENTS_STREAM, {"event": payload}, maxlen=STREAM_MAXLEN, approximate=True)
                await pipe.execute()
        except Exception as exc:  # noqa: BLE001 - events are best effort
            log.warning("events.publish_failed", kind=kind, error_type=type(exc).__name__)
