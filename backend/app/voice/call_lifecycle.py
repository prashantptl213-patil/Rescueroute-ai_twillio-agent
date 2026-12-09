"""Call lifecycle tracking in Redis.

Each call has a hash ``rr:call:{CallSid}`` that expires after
``SESSION_TTL_SECONDS``, and live calls are kept in the sorted set
``rr:calls:active`` (score = start time). Phase 6 adds durable PostgreSQL
records; Redis here is the fast, short-lived view of what is happening now.

Status updates go through a Lua script, so an out-of-order callback (for
example ``ringing`` arriving after ``completed``) can never move a call
backwards, even when two callbacks are processed at the same moment.
"""

from __future__ import annotations

import json
import secrets
import time
from typing import Any

from redis.asyncio import Redis

from app.schemas.twilio import STATUS_RANK, TERMINAL_STATUSES, StatusCallback, VoiceWebhook
from app.utils.privacy import mask_phone

ACTIVE_CALLS_KEY = "rr:calls:active"


STREAM_TOKEN_TTL_SECONDS = 120
MAX_TRANSCRIPT_ENTRIES = 500


def call_key(call_sid: str) -> str:
    return f"rr:call:{call_sid}"


def transcript_key(call_sid: str) -> str:
    return f"rr:call:{call_sid}:transcript"


def tool_log_key(call_sid: str) -> str:
    return f"rr:call:{call_sid}:tools"


def stream_token_key(call_sid: str) -> str:
    return f"rr:stream_token:{call_sid}"


# KEYS[1] call hash, KEYS[2] active set
# ARGV[1] new rank, ARGV[2] ttl, ARGV[3] call sid, ARGV[4] now, ARGV[5] is_terminal ("1"/"0"),
# ARGV[6..] field/value pairs
_APPLY_STATUS = """
local current = redis.call('HGET', KEYS[1], 'status_rank')
if current and tonumber(current) > tonumber(ARGV[1]) then
  return 0
end
for i = 6, #ARGV, 2 do
  redis.call('HSET', KEYS[1], ARGV[i], ARGV[i + 1])
end
redis.call('HSET', KEYS[1], 'status_rank', ARGV[1])
if not redis.call('HEXISTS', KEYS[1], 'started_at') then
  redis.call('HSET', KEYS[1], 'started_at', ARGV[4])
end
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
if ARGV[5] == '1' then
  redis.call('ZREM', KEYS[2], ARGV[3])
else
  redis.call('ZADD', KEYS[2], 'NX', tonumber(ARGV[4]), ARGV[3])
end
return 1
"""


class CallLifecycleStore:
    def __init__(self, redis: Redis, ttl_seconds: int, stale_after_seconds: int) -> None:
        self._redis = redis
        self._ttl = ttl_seconds
        # A call whose final status callback never arrives (for example because
        # no status callback URL is configured) leaves the active set after this.
        self._stale_after = stale_after_seconds
        self._apply = redis.register_script(_APPLY_STATUS)

    async def _apply_status(self, call_sid: str, status: str, fields: dict[str, Any]) -> bool:
        now = time.time()
        fields = {**fields, "status": status, "updated_at": f"{now:.3f}"}
        flat: list[str] = []
        for name, value in fields.items():
            if value is not None:
                flat += [name, str(value)]
        is_terminal = "1" if status in TERMINAL_STATUSES else "0"
        applied = await self._apply(
            keys=[call_key(call_sid), ACTIVE_CALLS_KEY],
            args=[STATUS_RANK[status], self._ttl, call_sid, f"{now:.3f}", is_terminal, *flat],
        )
        return bool(applied)

    async def record_incoming(self, call: VoiceWebhook) -> bool:
        """Record a newly arrived call. The caller number is stored masked."""
        return await self._apply_status(
            call.call_sid,
            call.call_status,
            {
                "call_sid": call.call_sid,
                "direction": call.direction,
                "from_masked": mask_phone(call.from_number),
                "to": call.to_number,
                "caller_city": call.caller_city,
                "caller_state": call.caller_state,
                "caller_country": call.caller_country,
            },
        )

    async def record_status(self, callback: StatusCallback) -> bool:
        """Apply a status callback. Returns False when it was stale and ignored."""
        return await self._apply_status(
            callback.call_sid,
            callback.call_status,
            {"call_sid": callback.call_sid, "duration_seconds": callback.call_duration},
        )

    async def record_web_call(self, call_sid: str) -> bool:
        """Record a browser call (no phone number, no Twilio). It counts as answered at once."""
        return await self._apply_status(
            call_sid,
            "in-progress",
            {"call_sid": call_sid, "direction": "web", "from_masked": "Web caller", "to": "web"},
        )

    async def mark_finished(self, call_sid: str, status: str = "completed") -> bool:
        """Final status for a call that gets no Twilio status callback (browser calls)."""
        return await self._apply_status(call_sid, status, {"call_sid": call_sid})

    async def get(self, call_sid: str) -> dict[str, str] | None:
        data = await self._redis.hgetall(call_key(call_sid))
        return data or None

    async def active_call_sids(self) -> list[str]:
        await self._redis.zremrangebyscore(ACTIVE_CALLS_KEY, "-inf", time.time() - self._stale_after)
        return await self._redis.zrange(ACTIVE_CALLS_KEY, 0, -1)

    async def set_fields(self, call_sid: str, **fields: object) -> None:
        """Store extra facts about a call (stream SID, stage, latency...)."""
        values = {name: str(value) for name, value in fields.items() if value is not None}
        if not values:
            return
        key = call_key(call_sid)
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hset(key, mapping=values)
            pipe.expire(key, self._ttl)
            await pipe.execute()

    async def append_transcript(self, call_sid: str, role: str, text: str) -> None:
        entry = json.dumps({"role": role, "text": text, "ts": round(time.time(), 3)})
        key = transcript_key(call_sid)
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.rpush(key, entry)
            pipe.ltrim(key, -MAX_TRANSCRIPT_ENTRIES, -1)
            pipe.expire(key, self._ttl)
            await pipe.execute()

    async def append_tool_log(self, call_sid: str, entry: dict[str, Any]) -> None:
        key = tool_log_key(call_sid)
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.rpush(key, json.dumps({**entry, "ts": round(time.time(), 3)}))
            pipe.ltrim(key, -MAX_TRANSCRIPT_ENTRIES, -1)
            pipe.expire(key, self._ttl)
            await pipe.execute()

    async def tool_log(self, call_sid: str) -> list[dict[str, Any]]:
        return [json.loads(item) for item in await self._redis.lrange(tool_log_key(call_sid), 0, -1)]

    async def transcript(self, call_sid: str) -> list[dict[str, Any]]:
        return [json.loads(item) for item in await self._redis.lrange(transcript_key(call_sid), 0, -1)]

    async def issue_stream_token(self, call_sid: str) -> str:
        """A single-use secret that binds the media WebSocket to this call."""
        token = secrets.token_urlsafe(24)
        await self._redis.set(stream_token_key(call_sid), token, ex=STREAM_TOKEN_TTL_SECONDS)
        return token

    async def consume_stream_token(self, call_sid: str, token: str | None) -> bool:
        """True only for the token issued for this call, and only once."""
        stored = await self._redis.getdel(stream_token_key(call_sid))
        return bool(stored and token and secrets.compare_digest(stored, token))
