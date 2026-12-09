"""Operator API for bookings: list, inspect, and move through the dispatch lifecycle."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, Field

from app.api.auth import Operator
from app.services.bookings import TRANSITIONS, InvalidTransitionError
from app.services.dispatch import DispatchService, booking_detail, list_bookings

router = APIRouter(prefix="/api/bookings", tags=["bookings"])

BookingStatus = Literal[
    "REQUESTED",
    "QUOTED",
    "CONFIRMED",
    "ASSIGNED",
    "EN_ROUTE",
    "ARRIVED",
    "IN_PROGRESS",
    "COMPLETED",
    "CANCELLED",
    "FAILED",
]
Reference = Annotated[str, Path(pattern=r"^RR-[A-Z2-9]{6}$")]


class StatusChange(BaseModel):
    status: BookingStatus
    note: str | None = Field(default=None, max_length=200)


def _dispatch(request: Request) -> DispatchService:
    dispatch = getattr(request.app.state, "dispatch", None)
    if dispatch is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Dispatch is not available")
    return dispatch


@router.get("")
async def get_bookings(
    request: Request,
    _: Operator,
    status_filter: Annotated[BookingStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    items = await list_bookings(request.app.state.database.sessionmaker, status=status_filter, limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/{reference}")
async def get_booking(reference: Reference, request: Request, _: Operator) -> dict[str, Any]:
    detail = await booking_detail(request.app.state.database.sessionmaker, reference)
    if detail is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Booking not found")
    detail["allowed_next"] = sorted(TRANSITIONS.get(detail["status"], set()))
    return detail


@router.post("/{reference}/status")
async def change_status(
    reference: Reference, change: StatusChange, request: Request, actor: Operator
) -> dict[str, Any]:
    if change.status == "CANCELLED" and not change.note:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "A reason (note) is required to cancel")
    try:
        booking, previous = await _dispatch(request).change_status(
            reference, change.status, actor=actor, note=change.note
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Booking not found") from exc
    except InvalidTransitionError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Transition not allowed: {exc}") from exc
    return {"reference": booking.reference, "previous": previous, "status": booking.status}
