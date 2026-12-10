"""Operator-only dashboard read models and the Redis-backed event stream."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request, status
from fastapi.responses import StreamingResponse
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.review import load_review
from app.api.auth import Operator
from app.config import Settings
from app.database import models as m
from app.dependencies import get_db_session, get_redis, settings_dependency
from app.events.publisher import EVENTS_STREAM
from app.utils.logging import get_logger
from app.voice.call_lifecycle import CallLifecycleStore

router = APIRouter(prefix="/api", tags=["dashboard"])
CallSid = Annotated[str, Path(pattern=r"^CA[A-Za-z0-9]{32}$")]
_STREAM_ID = re.compile(r"^\d+-\d+$")
XREAD_BLOCK_MS = 2_000
KEEPALIVE_SECONDS = 15
SSE_RETRY_MS = 2_000
log = get_logger("app.api.dashboard")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _unix_iso(value: str | None) -> str | None:
    try:
        return datetime.fromtimestamp(float(value), UTC).isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def _call_view(call: m.Call) -> dict[str, Any]:
    return {
        "call_sid": call.call_sid,
        "caller": call.caller_masked,
        "direction": call.direction,
        "status": call.status,
        "stage": call.workflow_stage,
        "started_at": _iso(call.started_at),
        "ended_at": _iso(call.ended_at),
        "end_reason": call.end_reason,
        "active": False,
    }


@router.get("/calls")
async def list_calls(
    _: Operator,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(settings_dependency)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    rows = await session.scalars(select(m.Call).order_by(m.Call.started_at.desc()).limit(limit))
    calls = {call.call_sid: _call_view(call) for call in rows}

    lifecycle = CallLifecycleStore(
        redis,
        ttl_seconds=settings.session_ttl_seconds,
        stale_after_seconds=settings.max_call_duration_seconds * 2,
    )
    active_sids = await lifecycle.active_call_sids()
    for call_sid in active_sids:
        if isinstance(call_sid, bytes):
            call_sid = call_sid.decode()
        fields = await lifecycle.get(call_sid) or {}
        view = calls.get(call_sid)
        if view is None:
            view = {
                "call_sid": call_sid,
                "caller": fields.get("from_masked", "anonymous"),
                "direction": fields.get("direction"),
                "started_at": _unix_iso(fields.get("started_at")),
                "ended_at": None,
                "end_reason": None,
            }
            calls[call_sid] = view
        view["status"] = fields.get("status", view.get("status"))
        view["stage"] = fields.get("workflow_stage", view.get("stage"))
        # Archived (its media stream ended) means the agent's part is over, even before
        # Twilio's final status arrives. Simulated calls never receive one.
        view["active"] = view.get("ended_at") is None

    items = sorted(calls.values(), key=lambda item: item.get("started_at") or "", reverse=True)[:limit]
    return {"items": items, "count": len(items)}


@router.get("/calls/{call_sid}")
async def get_call(
    call_sid: CallSid,
    _: Operator,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> dict[str, Any]:
    call = await session.scalar(select(m.Call).where(m.Call.call_sid == call_sid))
    if call is not None:
        transcripts = await session.scalars(
            select(m.CallTranscript).where(m.CallTranscript.call_id == call.id).order_by(m.CallTranscript.seq)
        )
        return {
            **_call_view(call),
            "transcript": [{"role": item.role, "text": item.text, "at": _iso(item.spoken_at)} for item in transcripts],
            "review": await load_review(session, call.id),
        }

    lifecycle = CallLifecycleStore(
        redis,
        ttl_seconds=settings.session_ttl_seconds,
        stale_after_seconds=settings.max_call_duration_seconds * 2,
    )
    fields = await lifecycle.get(call_sid)
    if fields is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Call not found")
    transcript = await lifecycle.transcript(call_sid)
    return {
        "call_sid": call_sid,
        "caller": fields.get("from_masked", "anonymous"),
        "direction": fields.get("direction"),
        "status": fields.get("status"),
        "stage": fields.get("workflow_stage"),
        "started_at": _unix_iso(fields.get("started_at")),
        "ended_at": None,
        "end_reason": fields.get("end_reason"),
        "active": True,
        "transcript": [
            {"role": item.get("role"), "text": item.get("text"), "at": _unix_iso(str(item.get("ts", "")))}
            for item in transcript
        ],
        "review": None,
    }


@router.get("/notifications")
async def list_notifications(
    _: Operator,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(m.Notification, m.Call.call_sid, m.Booking.reference)
            .outerjoin(m.Call, m.Notification.call_id == m.Call.id)
            .outerjoin(m.Booking, m.Notification.booking_id == m.Booking.id)
            .order_by(m.Notification.created_at.desc())
            .limit(limit)
        )
    ).all()
    items = [
        {
            "id": str(notification.id),
            "kind": notification.kind,
            "status": notification.status,
            "recipient": notification.to_masked,
            "error_code": notification.error_code,
            "call_sid": call_sid,
            "booking_reference": reference,
            "created_at": _iso(notification.created_at),
            "updated_at": _iso(notification.updated_at),
        }
        for notification, call_sid, reference in rows
    ]
    return {"items": items, "count": len(items)}


@router.get("/handoffs")
async def list_handoffs(
    _: Operator,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    rows = await session.scalars(
        select(m.AuditLog)
        .where(m.AuditLog.action == "call.handoff")
        .order_by(m.AuditLog.created_at.desc())
        .limit(limit)
    )
    items = [
        {
            "call_sid": row.entity_id,
            "summary": (row.details or {}).get("summary"),
            "created_at": _iso(row.created_at),
        }
        for row in rows
    ]
    return {"items": items, "count": len(items)}


@router.get("/events")
async def event_stream(
    request: Request,
    _: Operator,
    redis: Annotated[Redis, Depends(get_redis)],
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    cursor = last_event_id if last_event_id and _STREAM_ID.fullmatch(last_event_id) else "$"

    async def stream():
        nonlocal cursor
        yield f"retry: {SSE_RETRY_MS}\n\n"
        idle_since = time.monotonic()
        while not await request.is_disconnected():
            try:
                # Must stay below the shared client's socket timeout (3 s), or every read times out.
                entries = await redis.xread({EVENTS_STREAM: cursor}, count=100, block=XREAD_BLOCK_MS)
            except RedisError as exc:
                # End the stream; the browser reconnects with Last-Event-ID and misses nothing.
                log.warning("dashboard.events_read_failed", error_type=type(exc).__name__)
                return
            if not entries:
                if time.monotonic() - idle_since >= KEEPALIVE_SECONDS:
                    idle_since = time.monotonic()
                    yield ": keepalive\n\n"
                continue
            idle_since = time.monotonic()
            for _, messages in entries:
                for stream_id, fields in messages:
                    cursor = stream_id.decode() if isinstance(stream_id, bytes) else stream_id
                    payload = fields.get("event", fields.get(b"event"))
                    if isinstance(payload, bytes):
                        payload = payload.decode()
                    if not isinstance(payload, str):
                        continue
                    yield f"id: {cursor}\ndata: {payload}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


ACTIVE_STATUSES = ("CONFIRMED", "ASSIGNED", "EN_ROUTE", "ARRIVED", "IN_PROGRESS")
# Breakdown positions are shown on the map rounded to ~100 m: enough to see where a job is.
MAP_DECIMALS = 3


@router.get("/providers")
async def list_providers(
    _: Operator,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict[str, Any]:
    services = (await session.execute(select(m.ProviderService.provider_id, m.ProviderService.category))).all()
    by_provider: dict[Any, list[str]] = {}
    for provider_id, category in services:
        by_provider.setdefault(provider_id, []).append(category)
    rows = await session.scalars(select(m.Provider).order_by(m.Provider.code))
    items = [
        {
            "code": p.code,
            "name": p.name,
            "latitude": p.latitude,
            "longitude": p.longitude,
            "rating": p.rating,
            "available": p.is_available,
            "active_jobs": p.current_active_jobs,
            "max_jobs": p.max_active_jobs,
            "service_radius_km": p.service_radius_km,
            "services": sorted(by_provider.get(p.id, [])),
            "simulated": p.simulated,
        }
        for p in rows
    ]
    return {"items": items, "count": len(items)}


@router.get("/analytics")
async def analytics(
    _: Operator,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict[str, Any]:
    async def counts(column: Any) -> dict[str, int]:
        rows = (await session.execute(select(column, func.count()).group_by(column))).all()
        return {str(key): int(n) for key, n in rows if key is not None}

    averages = (
        await session.execute(select(func.avg(m.Booking.eta_minutes), func.avg(m.Booking.price), func.count()))
    ).one()
    durations = (
        await session.execute(
            select(func.avg(func.extract("epoch", m.Call.ended_at - m.Call.started_at))).where(
                m.Call.ended_at.is_not(None)
            )
        )
    ).scalar()
    handoffs = await session.scalar(select(func.count()).where(m.AuditLog.action == "call.handoff"))
    bookings_total = int(averages[2])
    calls_by_status = await counts(m.Call.status)
    calls_total = sum(calls_by_status.values())
    return {
        "calls": {
            "total": calls_total,
            "by_status": calls_by_status,
            "by_end_reason": await counts(m.Call.end_reason),
            "average_duration_seconds": round(float(durations), 1) if durations is not None else None,
            "booking_conversion": round(bookings_total / calls_total, 3) if calls_total else None,
        },
        "bookings": {
            "total": bookings_total,
            "by_status": await counts(m.Booking.status),
            "by_service": await counts(m.Booking.category),
            "average_eta_minutes": round(float(averages[0]), 1) if averages[0] is not None else None,
            "average_price": round(float(averages[1]), 2) if averages[1] is not None else None,
        },
        "notifications": {"by_status": await counts(m.Notification.status)},
        "handoffs": int(handoffs or 0),
        "voice": await _voice_metrics(session),
        "reviews": {
            "reviewed": int(await session.scalar(select(func.count()).select_from(m.CallReview)) or 0),
            "average_quality": _round(await session.scalar(select(func.avg(m.CallReview.quality_score)))),
            "by_sentiment": await counts(m.CallReview.sentiment),
            "by_outcome": await counts(m.CallReview.outcome),
        },
        "tools": await _tool_metrics(session),
        "providers": {
            "total": int(await session.scalar(select(func.count()).select_from(m.Provider)) or 0),
            "available": int(
                await session.scalar(
                    select(func.count()).where(
                        m.Provider.is_available, m.Provider.current_active_jobs < m.Provider.max_active_jobs
                    )
                )
                or 0
            ),
        },
    }


def _round(value: object) -> float | None:
    return round(float(value), 1) if value is not None else None  # type: ignore[arg-type]


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 1) if values else None


async def _voice_metrics(session: AsyncSession, recent: int = 200) -> dict[str, Any]:
    """Per-call voice metrics recorded by the bridge (stored as strings), averaged over recent calls."""
    rows = await session.scalars(
        select(m.Call.metrics).where(m.Call.metrics.is_not(None)).order_by(m.Call.started_at.desc()).limit(recent)
    )
    measured = [r for r in rows if isinstance(r, dict)]

    def values(key: str) -> list[float]:
        out = []
        for metrics in measured:
            try:
                out.append(float(metrics[key]))
            except (KeyError, TypeError, ValueError):
                continue
        return out

    return {
        "calls_measured": len(measured),
        "response_latency_median_ms": _mean(values("response_latency_median_ms")),
        "response_latency_p95_ms": _mean(values("response_latency_p95_ms")),
        "first_audio_ms": _mean(values("first_audio_ms")),
        "interruptions_per_call": _mean(values("interruptions")),
        "interruption_clear_ms": _mean(values("interruption_clear_median_ms")),
        "gemini_connect_ms": _mean(values("gemini_connect_ms")),
    }


async def _tool_metrics(session: AsyncSession) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(
                m.ToolExecutionLog.tool_name,
                func.count(),
                func.count().filter(m.ToolExecutionLog.status != "ok"),
                func.avg(m.ToolExecutionLog.duration_ms),
            )
            .group_by(m.ToolExecutionLog.tool_name)
            .order_by(func.count().desc())
        )
    ).all()
    return [
        {"tool": name, "calls": int(n), "failures": int(failed), "average_ms": round(float(avg or 0), 1)}
        for name, n, failed, avg in rows
    ]


@router.get("/map")
async def map_view(
    _: Operator,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(m.Booking, m.Provider, m.ServiceRequest)
            .join(m.Provider, m.Booking.provider_id == m.Provider.id)
            .join(m.ServiceRequest, m.Booking.service_request_id == m.ServiceRequest.id)
            .where(m.Booking.status.in_(ACTIVE_STATUSES))
            .order_by(m.Booking.created_at.desc())
            .limit(100)
        )
    ).all()
    jobs = []
    for booking, provider, request in rows:
        breakdown = (
            {"latitude": round(request.latitude, MAP_DECIMALS), "longitude": round(request.longitude, MAP_DECIMALS)}
            if request.latitude is not None and request.longitude is not None
            else None
        )
        jobs.append(
            {
                "reference": booking.reference,
                "status": booking.status,
                "service": booking.category,
                "eta_minutes": booking.eta_minutes,
                "breakdown": breakdown,
                "provider": {
                    "code": provider.code,
                    "name": provider.name,
                    "latitude": provider.latitude,
                    "longitude": provider.longitude,
                },
            }
        )
    return {"jobs": jobs, "count": len(jobs)}
