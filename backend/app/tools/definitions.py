"""The RescueRoute tools: argument models and handlers.

Handlers change ``ctx.state`` and return plain data for the model to speak
from. Prices, availability, eligibility and confirmation are decided here,
deterministically; the model never supplies a price or a provider it was not
given.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from datetime import UTC, datetime
from typing import Any

from pydantic import Field

from app.agent import workflow as wf
from app.agent.confirmation import asks_to_cancel, is_affirmative
from app.agent.state import (
    Confirmation,
    ConfirmedLocation,
    ProviderOption,
    Quote,
    SafetyStatus,
    ServiceCategory,
)
from app.services.bookings import InvalidTransitionError, ProviderUnavailableError
from app.services.geocoding import GeocodingError
from app.tools.context import ToolContext
from app.tools.registry import NoArgs, ToolArgs, ToolError, ToolRegistry, ToolSpec
from app.utils.logging import get_logger

log = get_logger("app.tools")

# How long confirm_booking waits for the caller's words to be transcribed.
TRANSCRIPT_GRACE_S = 1.5

# --------------------------------------------------------------------------- safety


class CheckSafetyArgs(ToolArgs):
    caller_safe: bool = Field(description="True only if the caller says they are in a safe place.")
    injuries: bool = Field(default=False, description="Anyone injured.")
    in_live_traffic: bool = Field(default=False, description="Vehicle or people in moving traffic lanes.")
    hazards: list[str] = Field(
        default_factory=list, max_length=10, description="Hazards mentioned: fire, smoke, crash, fuel leak, etc."
    )
    notes: str | None = Field(default=None, max_length=300)


_DANGER = re.compile(r"fire|smoke|flame|crash|collision|leak|injur|bleed|unconscious|weapon|threat", re.I)


async def check_safety(args: CheckSafetyArgs, ctx: ToolContext) -> dict[str, Any]:
    danger = (
        not args.caller_safe or args.injuries or args.in_live_traffic or any(_DANGER.search(h) for h in args.hazards)
    )
    ctx.state.safety = SafetyStatus.UNSAFE if danger else SafetyStatus.SAFE
    ctx.state.safety_notes = args.notes
    if danger:
        return {
            "status": "emergency",
            "can_continue_booking": False,
            "instruction": (
                "Tell the caller to get themselves to a safe place away from traffic and call "
                f"{ctx.settings.emergency_number} now. You cannot call emergency services for them. "
                "Only continue once they say they are safe."
            ),
        }
    return {"status": "safe", "can_continue_booking": True}


# --------------------------------------------------------------------------- vehicle and issue


class VehicleArgs(ToolArgs):
    make: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=40)
    colour: str | None = Field(default=None, max_length=30)
    year: int | None = Field(default=None, ge=1950, le=2030)
    plate: str | None = Field(default=None, max_length=12)
    fuel_type: str | None = Field(default=None, max_length=20, description="petrol, diesel, electric, hybrid")


async def collect_vehicle_details(args: VehicleArgs, ctx: ToolContext) -> dict[str, Any]:
    updates = args.model_dump(exclude_none=True)
    if not updates:
        raise ToolError("nothing_to_record", "No vehicle details were given.")
    vehicle = ctx.state.vehicle.model_copy(update=updates)
    if ctx.state.quote and vehicle != ctx.state.vehicle:
        ctx.state.invalidate_quote()
    ctx.state.vehicle = vehicle
    missing = [f for f in ("make", "model", "colour") if getattr(vehicle, f) is None]
    return {"recorded": sorted(updates), "still_missing": missing}


_KEYWORDS: list[tuple[ServiceCategory, re.Pattern[str]]] = [
    (ServiceCategory.LOCKOUT, re.compile(r"lock(ed)? out|keys? (locked|inside|in the car)|lost (my )?keys?", re.I)),
    (
        ServiceCategory.FUEL_DELIVERY,
        re.compile(r"out of (fuel|gas|petrol|diesel)|ran out|empty tank|no (gas|fuel)", re.I),
    ),
    (ServiceCategory.FLAT_TYRE, re.compile(r"flat|puncture|tyre|tire|blow ?out", re.I)),
    (ServiceCategory.BATTERY, re.compile(r"battery|won'?t (start|turn over)|jump ?start|dead car|clicking", re.I)),
    (ServiceCategory.TOWING, re.compile(r"tow|accident|crash|stuck in (a )?ditch|won'?t move|undriveable", re.I)),
    (ServiceCategory.MOBILE_MECHANIC, re.compile(r"engine|overheat|smok|noise|warning light|brake|belt|leak", re.I)),
]


class ClassifyArgs(ToolArgs):
    description: str = Field(min_length=2, max_length=500, description="The caller's own words about the problem.")
    suggested_category: ServiceCategory | None = Field(default=None, description="Your best guess, if any.")


async def classify_service_request(args: ClassifyArgs, ctx: ToolContext) -> dict[str, Any]:
    matched = [category for category, pattern in _KEYWORDS if pattern.search(args.description)]
    if matched:
        category = matched[0]
    elif args.suggested_category is not None:
        category = args.suggested_category
    else:
        category = ServiceCategory.OTHER
    if ctx.state.service_category not in (None, category):
        # A different service changes providers and price.
        ctx.state.providers = []
        ctx.state.invalidate_quote()
    ctx.state.service_category = category
    ctx.state.issue_summary = args.description
    return {
        "service": category.value,
        "needs_clarification": category is ServiceCategory.OTHER,
        "other_possibilities": [c.value for c in matched[1:]],
    }


# --------------------------------------------------------------------------- location


class ResolveLocationArgs(ToolArgs):
    description: str = Field(
        min_length=3,
        max_length=200,
        description="Address, intersection, landmark, city and state, or ZIP code, as the caller said it.",
    )


async def resolve_location(args: ResolveLocationArgs, ctx: ToolContext) -> dict[str, Any]:
    try:
        candidates = await ctx.services.geocoder.search(args.description)
    except GeocodingError as exc:
        raise ToolError(
            "location_service_unavailable",
            "The map lookup is not available right now. Ask for a nearby landmark or the nearest exit, and try again.",
        ) from exc
    ctx.state.location_query = args.description
    ctx.state.location_candidates = candidates
    if not candidates:
        return {
            "status": "no_match",
            "instruction": "Nothing matched. Ask for a street name with the town, a landmark, or a ZIP code.",
        }
    return {
        "status": "single_match" if len(candidates) == 1 else "multiple_matches",
        "candidates": [{"candidate_id": c.candidate_id, "label": c.label} for c in candidates],
        "instruction": "Read the most likely match back to the caller and ask them to confirm it before using it.",
    }


class ConfirmLocationArgs(ToolArgs):
    candidate_id: str = Field(pattern=r"^L\d{1,2}$", description="The candidate the caller confirmed.")
    details: str | None = Field(
        default=None, max_length=200, description="Extra details: side of the road, direction, landmark."
    )


async def confirm_location(args: ConfirmLocationArgs, ctx: ToolContext) -> dict[str, Any]:
    candidate = next((c for c in ctx.state.location_candidates if c.candidate_id == args.candidate_id), None)
    if candidate is None:
        raise ToolError("unknown_candidate", "That candidate is not one of the current matches.")
    new = ConfirmedLocation(
        label=candidate.label,
        latitude=candidate.latitude,
        longitude=candidate.longitude,
        source="geocoded",
        details=args.details,
    )
    if ctx.state.location and (ctx.state.location.latitude, ctx.state.location.longitude) != (
        new.latitude,
        new.longitude,
    ):
        ctx.state.providers = []
        ctx.state.invalidate_quote()
    ctx.state.location = new
    return {"confirmed_location": new.label}


# --------------------------------------------------------------------------- providers, route, quote


class FindProvidersArgs(ToolArgs):
    max_results: int = Field(default=3, ge=1, le=5)


def _option_view(o: ProviderOption, currency: str) -> dict[str, Any]:
    return {
        "provider_id": o.provider_id,
        "name": o.name,
        "eta_minutes": o.eta_minutes,
        "eta_is_estimate": o.eta_source == "estimate",
        "distance_km": o.distance_km,
        "rating": o.rating,
        "estimated_price": o.estimated_price,
        "currency": currency,
    }


async def find_available_providers(args: FindProvidersArgs, ctx: ToolContext) -> dict[str, Any]:
    state, loc = ctx.state, ctx.state.location
    if loc is None or state.service_category is None:  # the precondition guarantees both
        raise ToolError("not_ready", "Service and confirmed location are needed first.")
    options = ctx.services.catalog.find(
        state.service_category, loc.latitude, loc.longitude, datetime.now(UTC), limit=args.max_results
    )
    state.providers = options
    state.invalidate_quote()
    if not options:
        return {
            "status": "none_available",
            "instruction": "No simulated provider can reach this location for this service right now. "
            "Say so honestly and offer a human agent if available.",
        }
    return {"status": "found", "providers": [_option_view(o, ctx.settings.currency) for o in options]}


class ProviderArgs(ToolArgs):
    provider_id: str = Field(pattern=r"^PRV-\d{4}$")


def _candidate(ctx: ToolContext, provider_id: str) -> ProviderOption:
    option = next((p for p in ctx.state.providers if p.provider_id == provider_id), None)
    if option is None:
        raise ToolError("unknown_provider", "That provider is not among the current search results.")
    return option


async def calculate_route(args: ProviderArgs, ctx: ToolContext) -> dict[str, Any]:
    option = _candidate(ctx, args.provider_id)
    return {
        "provider_id": option.provider_id,
        "road_distance_km": option.distance_km,
        "method": "straight-line distance x 1.3 (routing service added in Phase 7)",
        "is_estimate": True,
    }


async def calculate_eta(args: ProviderArgs, ctx: ToolContext) -> dict[str, Any]:
    option = _candidate(ctx, args.provider_id)
    return {"provider_id": option.provider_id, "eta_minutes": option.eta_minutes, "is_estimate": True}


async def generate_quote(args: ProviderArgs, ctx: ToolContext) -> dict[str, Any]:
    state = ctx.state
    option = _candidate(ctx, args.provider_id)
    provider = ctx.services.catalog.get(option.provider_id)
    if provider is None:
        raise ToolError("unknown_provider", "That provider no longer exists.")
    if state.service_category is None:
        raise ToolError("not_ready", "The service is not known yet.")
    now = time.time()
    quote = Quote(
        quote_id="Q-" + secrets.token_hex(4).upper(),
        provider_id=provider.provider_id,
        provider_name=provider.name,
        service=state.service_category,
        price=provider.price_for(state.service_category, option.distance_km),
        currency=ctx.settings.currency,
        eta_minutes=option.eta_minutes,
        eta_source=option.eta_source,
        created_at=now,
        expires_at=now + ctx.settings.quote_ttl_seconds,
    )
    state.selected_provider_id = provider.provider_id
    state.quote = quote
    state.confirmation = None
    save_quote = getattr(ctx.services.bookings, "save_quote", None)
    if save_quote is not None:
        try:
            await save_quote(state, quote)
        except Exception as exc:  # noqa: BLE001 - the booking step records the quote again if needed
            log.warning("quote.persist_failed", error_type=type(exc).__name__)
    return {
        "quote_id": quote.quote_id,
        "provider": quote.provider_name,
        "service": quote.service.value,
        "price": quote.price,
        "currency": quote.currency,
        "eta_minutes": quote.eta_minutes,
        "eta_is_estimate": quote.eta_source == "estimate",
        "valid_for_minutes": ctx.settings.quote_ttl_seconds // 60,
        "instruction": "Tell the caller the price and estimated arrival, mention it is a simulated demo, and ask for "
        "a clear yes (or pressing 1) to book.",
    }


async def get_service_alternatives(args: NoArgs, ctx: ToolContext) -> dict[str, Any]:
    others = [p for p in ctx.state.providers if p.provider_id != ctx.state.selected_provider_id]
    return {
        "alternatives": [_option_view(o, ctx.settings.currency) for o in others],
        "note": "Generate a new quote for an alternative if the caller prefers it.",
    }


# --------------------------------------------------------------------------- confirmation and booking


class QuoteArgs(ToolArgs):
    quote_id: str = Field(pattern=r"^Q-[0-9A-F]{8}$")


def _current_quote(ctx: ToolContext, quote_id: str) -> Quote:
    quote = ctx.state.quote
    if quote is None or quote.quote_id != quote_id:
        raise ToolError("quote_not_current", "That quote is not the current one. Generate a new quote.")
    if quote.expired():
        ctx.state.invalidate_quote()
        raise ToolError("quote_expired", "The quote expired. Generate a fresh quote and ask again.")
    return quote


async def _wait_for_speech(ctx: ToolContext, since: float, accept: Any) -> str | None:
    """The caller's recent words if ``accept`` approves them, waiting briefly for late transcription."""
    deadline = time.monotonic() + TRANSCRIPT_GRACE_S
    while True:
        said = ctx.caller_input.speech_since(since)[-200:]
        if said and accept(said):
            return said
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(0.25)


async def confirm_booking(args: QuoteArgs, ctx: ToolContext) -> dict[str, Any]:
    quote = _current_quote(ctx, args.quote_id)
    deadline = time.monotonic() + TRANSCRIPT_GRACE_S
    while True:
        keys = ctx.caller_input.keys_since(quote.created_at)
        said = ctx.caller_input.speech_since(quote.created_at)
        if keys and keys[-1] == "1":
            method, evidence = "dtmf", "pressed 1"
            break
        if said and is_affirmative(said[-200:]):
            method, evidence = "voice", said[-200:]
            break
        if time.monotonic() >= deadline:
            return {
                "confirmed": False,
                "reason": "no_clear_yes_from_caller",
                "instruction": "Ask the caller directly whether they want to book this, and wait for a clear yes "
                "(or for them to press 1).",
            }
        await asyncio.sleep(0.25)  # the caller's words may still be being transcribed
    ctx.state.confirmation = Confirmation(
        quote_id=quote.quote_id, method=method, evidence=evidence, confirmed_at=time.time()
    )
    return {"confirmed": True, "method": method}


async def create_booking(args: QuoteArgs, ctx: ToolContext) -> dict[str, Any]:
    state = ctx.state
    quote = _current_quote(ctx, args.quote_id)
    if state.confirmation is None:
        raise ToolError("not_confirmed", "The caller has not confirmed this quote.")
    try:
        booking, created = await ctx.services.bookings.create(state, quote, state.confirmation)
    except ProviderUnavailableError as exc:
        state.providers = [p for p in state.providers if p.provider_id != quote.provider_id]
        state.invalidate_quote()
        raise ToolError(
            "provider_unavailable",
            "That provider just became unavailable. Apologise and offer the next best option.",
        ) from exc
    if created:
        ctx.services.catalog.reserve(quote.provider_id)  # keep the in-memory matching view in step
        if ctx.services.events is not None:
            await ctx.services.events.publish(
                "booking.created",
                call_sid=state.call_sid,
                reference=booking.reference,
                provider=booking.provider_name,
                service=booking.service,
                price=booking.price,
                currency=booking.currency,
                eta_minutes=booking.eta_minutes,
            )
    state.booking_reference = booking.reference
    state.booking_status = booking.status
    state.booking_created_at = booking.created_at
    return {
        "booking_reference": booking.reference,
        "status": booking.status,
        "provider": booking.provider_name,
        "eta_minutes": booking.eta_minutes,
        "price": booking.price,
        "currency": booking.currency,
        "spell_reference_out": " ".join(booking.reference.replace("-", "")),
    }


async def get_booking_status(args: NoArgs, ctx: ToolContext) -> dict[str, Any]:
    booking = await ctx.services.bookings.get(ctx.state.booking_reference)
    if booking is None or booking.call_sid != ctx.state.call_sid:
        raise ToolError("no_booking", "There is no booking on this call.")
    return {"booking_reference": booking.reference, "status": booking.status, "eta_minutes": booking.eta_minutes}


class CancelArgs(ToolArgs):
    reason: str | None = Field(default=None, max_length=200)


async def cancel_booking(args: CancelArgs, ctx: ToolContext) -> dict[str, Any]:
    state = ctx.state
    booking = await ctx.services.bookings.get(state.booking_reference)
    if booking is None or booking.call_sid != state.call_sid:
        raise ToolError("no_booking", "There is no booking on this call to cancel.")
    if booking.status == "CANCELLED":
        return {"booking_reference": booking.reference, "status": "CANCELLED", "already_cancelled": True}
    said = ctx.caller_input.speech_since(booking.created_at)
    if not asks_to_cancel(said[-300:]):
        return {
            "performed": False,
            "cancelled": False,
            "reason": "caller_did_not_ask_to_cancel",
            "instruction": "Only cancel when the caller clearly asks to. Ask them to confirm they want to cancel.",
        }
    try:
        await ctx.services.bookings.set_status(booking, "CANCELLED", actor="agent", note=args.reason)
    except InvalidTransitionError as exc:
        raise ToolError("cannot_cancel", f"This booking can no longer be cancelled ({booking.status}).") from exc
    ctx.services.catalog.release(booking.provider_id)
    state.booking_status = "CANCELLED"
    if ctx.services.events is not None:
        await ctx.services.events.publish("booking.cancelled", call_sid=state.call_sid, reference=booking.reference)
    return {"booking_reference": booking.reference, "status": "CANCELLED"}


# --------------------------------------------------------------------------- SMS and handoff


class SmsArgs(ToolArgs):
    caller_consented: bool = Field(description="True only if the caller explicitly agreed to receive a text.")


async def send_sms_confirmation(args: SmsArgs, ctx: ToolContext) -> dict[str, Any]:
    if not args.caller_consented:
        return {
            "performed": False,
            "sent": False,
            "reason": "no_consent",
            "instruction": "Only send a text if the caller wants one.",
        }
    # The model's word is not consent: the caller must have said yes since the booking was made.
    since = ctx.state.booking_created_at or 0.0
    said = await _wait_for_speech(ctx, since, is_affirmative)
    if said is None:
        return {
            "performed": False,
            "sent": False,
            "reason": "caller_did_not_agree",
            "instruction": "Only send a text if the caller clearly says yes to it. Ask them, or move on.",
        }
    ctx.state.sms_consent = True
    if not ctx.settings.enable_sms:
        return {
            "performed": False,
            "sent": False,
            "reason": "sms_disabled",
            "instruction": "Text messages are not available on this line. Repeat the booking reference slowly instead.",
        }
    # Phase 9 sends through Twilio Messaging with delivery callbacks.
    return {
        "performed": False,
        "sent": False,
        "reason": "sms_not_available_yet",
        "instruction": "Repeat the booking reference instead.",
    }


class HandoffArgs(ToolArgs):
    reason: str = Field(min_length=2, max_length=200)


async def request_human_handoff(args: HandoffArgs, ctx: ToolContext) -> dict[str, Any]:
    settings = ctx.settings
    if not (settings.enable_human_handoff and settings.human_handoff_number):
        return {
            "performed": False,
            "available": False,
            "instruction": "No human agent is available on this line. Say so, and offer to continue helping. "
            f"In an emergency the caller should call {settings.emergency_number}.",
        }
    ctx.state.handoff_requested = True
    ctx.request_end("handoff")
    return {
        "available": True,
        "instruction": "Tell the caller in one sentence that you are transferring them to a person now.",
    }


# --------------------------------------------------------------------------- registry


def build_registry() -> ToolRegistry:
    return ToolRegistry(
        [
            ToolSpec(
                "check_safety",
                "Record whether the caller is safe. Call as soon as you know; call again if it changes.",
                CheckSafetyArgs,
                check_safety,
            ),
            ToolSpec(
                "collect_vehicle_details",
                "Record vehicle details the caller gave (any subset).",
                VehicleArgs,
                collect_vehicle_details,
                precondition=wf.not_in_emergency,
            ),
            ToolSpec(
                "classify_service_request",
                "Classify the help needed from the caller's description of the problem.",
                ClassifyArgs,
                classify_service_request,
                precondition=wf.not_in_emergency,
            ),
            ToolSpec(
                "resolve_location",
                "Look up the place the caller described. Returns candidates that the caller must confirm.",
                ResolveLocationArgs,
                resolve_location,
                precondition=wf.not_in_emergency,
            ),
            ToolSpec(
                "confirm_location",
                "Record the location candidate the caller confirmed.",
                ConfirmLocationArgs,
                confirm_location,
                precondition=wf.LOCATION_CONFIRM,
            ),
            ToolSpec(
                "find_available_providers",
                "Find available providers for the confirmed location and service, best first.",
                FindProvidersArgs,
                find_available_providers,
                precondition=wf.PROVIDER_SEARCH,
            ),
            ToolSpec(
                "calculate_route",
                "Road distance from a found provider to the caller.",
                ProviderArgs,
                calculate_route,
                precondition=wf.PROVIDER_DETAIL,
            ),
            ToolSpec(
                "calculate_eta",
                "Estimated arrival time of a found provider.",
                ProviderArgs,
                calculate_eta,
                precondition=wf.PROVIDER_DETAIL,
            ),
            ToolSpec(
                "generate_quote",
                "Create a time-limited price quote for one found provider.",
                ProviderArgs,
                generate_quote,
                precondition=wf.QUOTING,
            ),
            ToolSpec(
                "get_service_alternatives",
                "Other found providers, for when the caller wants a different option.",
                NoArgs,
                get_service_alternatives,
                precondition=wf.PROVIDER_DETAIL,
            ),
            ToolSpec(
                "confirm_booking",
                "Record the caller's explicit yes to the current quote. Call only after asking and hearing yes.",
                QuoteArgs,
                confirm_booking,
                precondition=wf.CONFIRMING,
                timeout_s=5.0,
            ),
            ToolSpec(
                "create_booking",
                "Book the confirmed quote. Only after confirm_booking succeeded.",
                QuoteArgs,
                create_booking,
                side_effect=True,
                precondition=wf.BOOKING,
            ),
            ToolSpec(
                "get_booking_status",
                "Status of this call's booking.",
                NoArgs,
                get_booking_status,
                precondition=wf.has_booking,
            ),
            ToolSpec(
                "cancel_booking",
                "Cancel this call's booking when the caller clearly asks to.",
                CancelArgs,
                cancel_booking,
                side_effect=True,
                precondition=wf.has_booking,
            ),
            ToolSpec(
                "send_sms_confirmation",
                "Text the booking details to the caller, only with their consent.",
                SmsArgs,
                send_sms_confirmation,
                side_effect=True,
                precondition=wf.has_booking,
            ),
            ToolSpec(
                "request_human_handoff",
                "Transfer the caller to a human agent if one is available.",
                HandoffArgs,
                request_human_handoff,
                side_effect=True,
            ),
        ]
    )
