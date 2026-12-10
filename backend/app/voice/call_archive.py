"""After a call: copy its record from Redis to PostgreSQL and announce it."""

from __future__ import annotations

import asyncio

from app.agent.state import CallState
from app.database.repositories.calls import archive_call
from app.utils.logging import get_logger
from app.voice.call_lifecycle import CallLifecycleStore

log = get_logger("app.voice.archive")

ARCHIVE_LIMIT_S = 10.0


async def archive_finished_call(
    app_state: object, calls: CallLifecycleStore | None, call_sid: str, state: CallState | None, reason: str
) -> None:
    """Best effort: a database problem is logged, never raised (Redis keeps the data until its TTL)."""
    database = getattr(app_state, "database", None)
    events = getattr(app_state, "events", None)
    try:
        if calls is not None and database is not None:
            lifecycle = await calls.get(call_sid) or {}
            await asyncio.wait_for(
                archive_call(
                    database.sessionmaker,
                    call_sid=call_sid,
                    lifecycle=lifecycle,
                    transcript=await calls.transcript(call_sid),
                    tool_log=await calls.tool_log(call_sid),
                    state=state,
                ),
                ARCHIVE_LIMIT_S,
            )
            log.info("call.archived")
    except Exception as exc:  # noqa: BLE001
        log.error("call.archive_failed", error_type=type(exc).__name__)
    if events is not None:
        await events.publish(
            "call.ended",
            call_sid=call_sid,
            reason=reason,
            stage=state.stage.value if state else None,
            booking_reference=state.booking_reference if state else None,
        )
    reviewer = getattr(app_state, "call_reviewer", None)
    if reviewer is not None:
        reviewer.schedule(call_sid)  # in the background: the caller is never kept waiting for the review
