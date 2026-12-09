"""Structured, per-call workflow state.

One ``CallState`` exists per Call SID. Only backend code changes it (tool
handlers, via the workflow engine); the model only ever sees the parts a tool
returns. It is kept in Redis with a TTL so a reconnecting Gemini session or a
second backend process sees the same state; later phases also persist the
lasting parts (bookings, quotes) to PostgreSQL.
"""

from __future__ import annotations

import time
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field
from redis.asyncio import Redis


class WorkflowStage(StrEnum):
    SAFETY = "safety"
    ISSUE = "issue"
    VEHICLE = "vehicle"
    LOCATION = "location"
    PROVIDERS = "providers"
    QUOTE = "quote"
    CONFIRMATION = "confirmation"
    BOOKED = "booked"
    EMERGENCY = "emergency"
    HANDOFF = "handoff"
    CANCELLED = "cancelled"


class SafetyStatus(StrEnum):
    UNKNOWN = "unknown"
    SAFE = "safe"
    UNSAFE = "unsafe"


class ServiceCategory(StrEnum):
    BATTERY = "battery"
    FLAT_TYRE = "flat_tyre"
    TOWING = "towing"
    FUEL_DELIVERY = "fuel_delivery"
    MOBILE_MECHANIC = "mobile_mechanic"
    LOCKOUT = "lockout"
    OTHER = "other"


class Vehicle(BaseModel):
    make: str | None = None
    model: str | None = None
    colour: str | None = None
    year: int | None = None
    plate: str | None = None
    fuel_type: str | None = None

    @property
    def complete(self) -> bool:
        return bool(self.make and self.model)


class LocationCandidate(BaseModel):
    candidate_id: str
    label: str
    latitude: float
    longitude: float
    kind: str | None = None
    importance: float | None = None
    # "exact" (address or point), "street", or "area" (town, ZIP code): area-level matches need more detail.
    precision: str = "exact"
    distance_from_region_km: float | None = None
    source: str = "geocoded"  # "geocoded" or "gps_link"
    accuracy_m: float | None = None  # GPS accuracy reported by the caller's phone


class ConfirmedLocation(BaseModel):
    label: str
    latitude: float
    longitude: float
    source: str  # "geocoded" or "gps_link"
    details: str | None = None  # landmark, lane, direction of travel


class ProviderOption(BaseModel):
    provider_id: str
    name: str
    distance_km: float
    eta_minutes: int
    eta_source: str  # "route" (routing service) or "estimate" (straight-line fallback)
    rating: float
    estimated_price: float
    score: float
    # Normalised component scores in [0, 1] (higher is better), for transparency in the dashboard.
    components: dict[str, float] = Field(default_factory=dict)


class Quote(BaseModel):
    quote_id: str
    provider_id: str
    provider_name: str
    service: ServiceCategory
    price: float
    currency: str
    eta_minutes: int
    eta_source: str
    created_at: float
    expires_at: float
    simulated: bool = True

    def expired(self, now: float | None = None) -> bool:
        return (now if now is not None else time.time()) >= self.expires_at


class Confirmation(BaseModel):
    quote_id: str
    method: str  # "voice" or "dtmf"
    evidence: str  # the caller words or key that confirmed (for the audit log)
    confirmed_at: float


class CallState(BaseModel):
    call_sid: str
    caller: str = "anonymous"  # masked phone number, never the full number
    caller_key: str | None = None  # keyed hash of the number (returning-caller checks); None if withheld
    # Failed booking-reference lookups on this call (guessing references is limited).
    lookup_failures: int = 0
    stage: WorkflowStage = WorkflowStage.SAFETY
    safety: SafetyStatus = SafetyStatus.UNKNOWN
    safety_notes: str | None = None
    issue_summary: str | None = None
    service_category: ServiceCategory | None = None
    vehicle: Vehicle = Field(default_factory=Vehicle)
    location_query: str | None = None
    location_candidates: list[LocationCandidate] = Field(default_factory=list)
    location: ConfirmedLocation | None = None
    providers: list[ProviderOption] = Field(default_factory=list)
    selected_provider_id: str | None = None
    quote: Quote | None = None
    confirmation: Confirmation | None = None
    booking_reference: str | None = None
    booking_status: str | None = None
    booking_created_at: float | None = None
    # A booking from an earlier call, found by reference and verified to belong to this phone number.
    linked_booking_reference: str | None = None
    sms_consent: bool = False
    handoff_requested: bool = False
    handoff_reason: str | None = None
    updated_at: float = Field(default_factory=time.time)

    @property
    def location_confirmed(self) -> bool:
        return self.location is not None

    def invalidate_quote(self) -> None:
        """Details that affect price or provider changed: the quote and its confirmation are void."""
        self.quote = None
        self.confirmation = None

    def summary(self) -> dict[str, Any]:
        """What the model may see about the call so far (no internal identifiers beyond the quote)."""
        return {
            "stage": self.stage.value,
            "safety": self.safety.value,
            "service": self.service_category.value if self.service_category else None,
            "vehicle": self.vehicle.model_dump(exclude_none=True, exclude={"plate"}),
            "location": self.location.label if self.location else None,
            "location_confirmed": self.location_confirmed,
            "quote_id": self.quote.quote_id if self.quote else None,
            "booking_reference": self.booking_reference,
        }


def state_key(call_sid: str) -> str:
    return f"rr:call:{call_sid}:state"


class CallStateStore:
    def __init__(self, redis: Redis, ttl_seconds: int) -> None:
        self._redis = redis
        self._ttl = ttl_seconds

    async def load(self, call_sid: str, *, caller: str = "anonymous", caller_key: str | None = None) -> CallState:
        raw = await self._redis.get(state_key(call_sid))
        if raw:
            return CallState.model_validate_json(raw)
        return CallState(call_sid=call_sid, caller=caller, caller_key=caller_key)

    async def save(self, state: CallState) -> None:
        state.updated_at = time.time()
        await self._redis.set(state_key(state.call_sid), state.model_dump_json(), ex=self._ttl)
