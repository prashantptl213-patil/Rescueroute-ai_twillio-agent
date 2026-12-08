"""Registry of the calls this process is currently bridging.

Used to enforce ``MAX_CONCURRENT_CALLS`` and to shut every call down cleanly
when the server stops. State for a call lives in its own ``CallBridge``
object; nothing about one call is shared with another.
"""

from __future__ import annotations

import asyncio
from typing import Protocol


class StoppableCall(Protocol):
    call_sid: str

    async def stop(self, reason: str) -> None: ...


class CallLimitReachedError(RuntimeError):
    pass


class CallSessionRegistry:
    def __init__(self, max_calls: int) -> None:
        self.max_calls = max_calls
        self._calls: dict[str, StoppableCall] = {}
        self._lock = asyncio.Lock()

    @property
    def active_count(self) -> int:
        return len(self._calls)

    def has_capacity(self) -> bool:
        return len(self._calls) < self.max_calls

    def is_active(self, call_sid: str) -> bool:
        return call_sid in self._calls

    async def register(self, call: StoppableCall) -> None:
        async with self._lock:
            if call.call_sid in self._calls:
                raise CallLimitReachedError(f"call {call.call_sid} already has an active media stream")
            if len(self._calls) >= self.max_calls:
                raise CallLimitReachedError("maximum concurrent calls reached")
            self._calls[call.call_sid] = call

    async def unregister(self, call_sid: str) -> None:
        async with self._lock:
            self._calls.pop(call_sid, None)

    async def shutdown(self) -> None:
        """Stop every active call (graceful server shutdown)."""
        async with self._lock:
            calls = list(self._calls.values())
        await asyncio.gather(*(call.stop("server_shutdown") for call in calls), return_exceptions=True)
