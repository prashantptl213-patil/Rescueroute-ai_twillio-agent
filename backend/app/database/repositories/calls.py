"""Archiving a finished call from Redis (live state) into PostgreSQL (permanent record).

During a call everything lives in Redis, off the audio path. When the call
ends, the call row, transcript, tool-execution log and service request are
written in one transaction. Re-archiving the same call is safe: rows are
upserted or replaced, never duplicated.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.state import CallState
from app.database import models as m
from app.services.bookings import upsert_call, upsert_service_request


def _ts(value: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(value), UTC)
    except (TypeError, ValueError):
        return None


async def archive_call(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    call_sid: str,
    lifecycle: dict[str, str],
    transcript: list[dict[str, Any]],
    tool_log: list[dict[str, Any]],
    state: CallState | None,
) -> None:
    metrics = {k[2:]: v for k, v in lifecycle.items() if k.startswith("m_")}
    async with sessionmaker() as session, session.begin():
        call_id = await upsert_call(
            session, call_sid, lifecycle.get("from_masked") or "anonymous", lifecycle.get("caller_key")
        )
        await session.execute(
            pg_insert(m.Call)
            .values(call_sid=call_sid)
            .on_conflict_do_update(
                index_elements=[m.Call.call_sid],
                set_={
                    "status": lifecycle.get("status"),
                    "direction": lifecycle.get("direction"),
                    "end_reason": lifecycle.get("end_reason"),
                    "workflow_stage": (state.stage.value if state else lifecycle.get("workflow_stage")),
                    "ended_at": datetime.now(UTC),
                    "metrics": metrics or None,
                    "updated_at": datetime.now(UTC),
                },
            )
        )
        if transcript:
            await session.execute(
                pg_insert(m.CallTranscript)
                .values(
                    [
                        {
                            "call_id": call_id,
                            "seq": i,
                            "role": entry["role"] if entry.get("role") in ("caller", "agent") else "system",
                            "text": str(entry.get("text", ""))[:4000],
                            "spoken_at": _ts(entry.get("ts")),
                        }
                        for i, entry in enumerate(transcript)
                    ]
                )
                .on_conflict_do_nothing(index_elements=[m.CallTranscript.call_id, m.CallTranscript.seq])
            )
        await session.execute(delete(m.ToolExecutionLog).where(m.ToolExecutionLog.call_id == call_id))
        for entry in tool_log:
            session.add(
                m.ToolExecutionLog(
                    call_id=call_id,
                    tool_name=str(entry.get("tool"))[:64],
                    status=str(entry.get("status"))[:24],
                    duration_ms=float(entry.get("duration_ms") or 0),
                    workflow_stage=entry.get("stage"),
                    executed_at=_ts(entry.get("ts")),
                )
            )
        if state is not None and state.service_category is not None:
            await upsert_service_request(session, call_id, state)
