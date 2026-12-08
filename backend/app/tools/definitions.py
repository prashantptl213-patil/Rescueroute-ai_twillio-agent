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
    LocationCandidate,
    ProviderOption,
    Quote,
    SafetyStatus,
    ServiceCategory,
)
from app.services.bookings import (
    REFERENCE_ALPHABET,
    Booking,
    InvalidTransitionError,
    ProviderUnavailableError,
    QuoteNotValidError,
)
from app.services.geo import haversine_km
from app.services.geocoding import GeocodingError
from app.services.notifications import confirmation_text
from app.services.sms import SmsError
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
    limit = ctx.settings.service_area_km
    inside = [c for c in candidates if c.distance_from_region_km is None or c.distance_from_region_km <= limit]
    inside = [c.model_copy(update={"candidate_id": f"L{i + 1}"}) for i, c in enumerate(inside)]
    ctx.state.location_candidates = inside
    if not inside:
        if candidates:
            return {
                "status": "outside_service_area",
                "instruction": "The place found is outside the demonstration service area "
                f"({ctx.settings.demo_region_name} and about {round(limit)} km around it). Check with the caller "
                "that you understood the place correctly; if it is right, explain that this demo cannot send help "
                "there.",
            }
        return {
            "status": "no_match",
            "instruction": "Nothing matched. Ask for a street name with the town, a landmark, or a ZIP code"
            + (", or offer to text them a link to share their phone's location." if _can_text(ctx) else "."),
        }
    result: dict[str, Any] = {
        "status": "single_match" if len(inside) == 1 else "multiple_matches",
        "candidates": [{"candidate_id": c.candidate_id, "label": c.label, "precision": c.precision} for c in inside],
        "instruction": "Read the most likely match back to the caller in simple words and ask them to confirm it "
        "before using it.",
    }
    if inside[0].precision == "area":
        result["instruction"] += (
            " This match is only a town or ZIP code area: after the caller confirms it, ask for the street, a "
            "landmark or the nearest exit and pass it as details"
            + (", or offer to text a location-sharing link." if _can_text(ctx) else ".")
        )
    return result


def _can_text(ctx: ToolContext) -> bool:
    return ctx.services.sms is not None and ctx.services.links is not None and ctx.settings.public_origin is not None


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
        source=candidate.source,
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


ETA_BASIS = {
    "route": "road route without live traffic, plus dispatch time",
    "estimate": "straight-line estimate (routing unavailable)",
}


def _option_view(o: ProviderOption, currency: str) -> dict[str, Any]:
    return {
        "provider_id": o.provider_id,
        "name": o.name,
        "eta_minutes": o.eta_minutes,
        "eta_is_estimate": True,  # simulated providers; no live traffic
        "eta_basis": ETA_BASIS.get(o.eta_source, o.eta_source),
        "distance_km": o.distance_km,
        "rating": o.rating,
        "estimated_price": o.estimated_price,
        "currency": currency,
    }


async def find_available_providers(args: FindProvidersArgs, ctx: ToolContext) -> dict[str, Any]:
    state, loc = ctx.state, ctx.state.location
    if loc is None or state.service_category is None:  # the precondition guarantees both
        raise ToolError("not_ready", "Service and confirmed location are needed first.")
    options = await ctx.services.matcher.find(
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


async def _routed(ctx: ToolContext, provider_id: str) -> ProviderOption:
    """The search result for a provider, re-routed if it only had an estimate (the quote uses the update)."""
    option = _candidate(ctx, provider_id)
    loc, service = ctx.state.location, ctx.state.service_category
    if loc is None or service is None:
        return option
    updated = await ctx.services.matcher.refresh(option, service, loc.latitude, loc.longitude)
    if updated is not option:
        ctx.state.providers = [updated if p.provider_id == provider_id else p for p in ctx.state.providers]
    return updated


async def calculate_route(args: ProviderArgs, ctx: ToolContext) -> dict[str, Any]:
    option = await _routed(ctx, args.provider_id)
    return {
        "provider_id": option.provider_id,
        "road_distance_km": option.distance_km,
        "basis": ETA_BASIS.get(option.eta_source, option.eta_source),
        "is_estimate": option.eta_source != "route",
    }


async def calculate_eta(args: ProviderArgs, ctx: ToolContext) -> dict[str, Any]:
    option = await _routed(ctx, args.provider_id)
    return {
        "provider_id": option.provider_id,
        "eta_minutes": option.eta_minutes,
        "basis": ETA_BASIS.get(option.eta_source, option.eta_source),
        "is_estimate": True,
    }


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
        "eta_is_estimate": True,
        "eta_basis": ETA_BASIS.get(quote.eta_source, quote.eta_source),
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
    except QuoteNotValidError as exc:
        state.invalidate_quote()
        raise ToolError(
            "quote_expired" if exc.reason == "expired" else "quote_not_current",
            "That quote can no longer be booked. Generate a fresh quote, tell the caller, and ask again.",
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


STATUS_WORDS = {
    "CONFIRMED": "confirmed, waiting for the provider to accept",
    "ASSIGNED": "accepted by the provider",
    "EN_ROUTE": "on the way",
    "ARRIVED": "arrived at the caller's location",
    "IN_PROGRESS": "work in progress",
    "COMPLETED": "completed",
    "CANCELLED": "cancelled",
    "FAILED": "could not be completed",
}


async def _authorized_booking(ctx: ToolContext) -> Booking:
    """This call's booking, or the linked booking of a verified returning caller."""
    state = ctx.state
    if state.booking_reference:
        booking = await ctx.services.bookings.get(state.booking_reference)
        if booking is not None and booking.call_sid == state.call_sid:
            return booking
    if state.linked_booking_reference:
        get_for_caller = getattr(ctx.services.bookings, "get_for_caller", None)
        if get_for_caller is not None:
            booking = await get_for_caller(state.linked_booking_reference, state.caller_key)
            if booking is not None:
                return booking
    raise ToolError("no_booking", "There is no booking on this call.")


async def get_booking_status(args: NoArgs, ctx: ToolContext) -> dict[str, Any]:
    booking = await _authorized_booking(ctx)
    return {
        "booking_reference": booking.reference,
        "status": booking.status,
        "status_meaning": STATUS_WORDS.get(booking.status, booking.status.lower()),
        "provider": booking.provider_name,
        "quoted_eta_minutes": booking.eta_minutes,
    }


MAX_LOOKUP_FAILURES = 3
_REFERENCE_CHARS = re.compile(r"[^A-Z0-9]")


class LookupArgs(ToolArgs):
    reference: str = Field(
        min_length=6, max_length=24, description="The booking reference the caller read out, e.g. RR-7KQ2MX."
    )


def normalise_reference(spoken: str) -> str | None:
    compact = _REFERENCE_CHARS.sub("", spoken.upper())
    if compact.startswith("RR") and len(compact) == 8:
        compact = compact[2:]
    if len(compact) != 6 or any(c not in REFERENCE_ALPHABET for c in compact):
        return None
    return "RR-" + compact


async def lookup_booking(args: LookupArgs, ctx: ToolContext) -> dict[str, Any]:
    state = ctx.state
    if not state.caller_key:
        return {
            "found": False,
            "reason": "caller_number_withheld",
            "instruction": "This caller's number is withheld, so an earlier booking cannot be verified on this call. "
            "Offer to help with a new request instead.",
        }
    if state.lookup_failures >= MAX_LOOKUP_FAILURES:
        raise ToolError("too_many_attempts", "Too many unsuccessful lookups on this call. Offer a new request.")
    reference = normalise_reference(args.reference)
    get_for_caller = getattr(ctx.services.bookings, "get_for_caller", None)
    booking = await get_for_caller(reference, state.caller_key) if reference and get_for_caller else None
    if booking is None:
        state.lookup_failures += 1
        # The same answer whether the reference does not exist or belongs to another number.
        return {
            "found": False,
            "reason": "not_found_for_this_number",
            "instruction": "No booking with that reference was made from this phone number. Ask the caller to read "
            "it again character by character, or offer a new request.",
        }
    state.linked_booking_reference = booking.reference
    return {
        "found": True,
        "booking_reference": booking.reference,
        "status": booking.status,
        "status_meaning": STATUS_WORDS.get(booking.status, booking.status.lower()),
        "provider": booking.provider_name,
        "service": booking.service,
    }


class CancelArgs(ToolArgs):
    reason: str | None = Field(default=None, max_length=200)


async def cancel_booking(args: CancelArgs, ctx: ToolContext) -> dict[str, Any]:
    state = ctx.state
    booking = await _authorized_booking(ctx)
    if booking.status == "CANCELLED":
        return {"booking_reference": booking.reference, "status": "CANCELLED", "already_cancelled": True}
    # The caller must have asked to cancel on this call (after the booking, if it was made on this call).
    since = booking.created_at if booking.call_sid == state.call_sid else 0.0
    said = ctx.caller_input.speech_since(since)
    if not asks_to_cancel(said[-300:]):
        return {
            "performed": False,
            "cancelled": False,
            "reason": "caller_did_not_ask_to_cancel",
            "instruction": "Only cancel when the caller clearly asks to. Ask them to confirm they want to cancel.",
        }
    note = args.reason or "caller asked to cancel"
    try:
        if ctx.services.dispatch is not None:  # publishes booking.status and notifies listeners
            await ctx.services.dispatch.change_status(booking.reference, "CANCELLED", actor="caller", note=note)
        else:
            await ctx.services.bookings.set_status(booking, "CANCELLED", actor="caller", note=note)
    except InvalidTransitionError as exc:
        raise ToolError("cannot_cancel", f"This booking can no longer be cancelled ({booking.status}).") from exc
    ctx.services.catalog.release(booking.provider_id)
    if booking.reference == state.booking_reference:
        state.booking_status = "CANCELLED"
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
    notifications = ctx.services.notifications
    booking = await ctx.services.bookings.get(ctx.state.booking_reference)
    if not ctx.settings.enable_sms or notifications is None or not notifications.enabled:
        return {
            "performed": False,
            "sent": False,
            "reason": "sms_disabled",
            "instruction": "Text messages are not available on this line. Repeat the booking reference slowly instead.",
        }
    if booking is None or booking.call_sid != ctx.state.call_sid:
        raise ToolError("no_booking", "There is no booking on this call to text.")
    result = await notifications.send(
        kind="booking_confirmation",
        call_sid=ctx.state.call_sid,
        body=confirmation_text(
            reference=booking.reference,
            service=booking.service,
            provider=booking.provider_name,
            price=booking.price,
            currency=booking.currency,
            eta_minutes=booking.eta_minutes,
        ),
        idempotency_key=f"sms:booking_confirmation:{booking.reference}",
        booking_reference=booking.reference,
    )
    if result.status == "failed":
        return {
            "performed": False,
            "sent": False,
            "reason": "sms_failed",
            "instruction": "The text could not be sent. Apologise and read the booking reference slowly instead.",
        }
    enable_updates = getattr(ctx.services.bookings, "enable_sms_updates", None)
    if enable_updates is not None:
        await enable_updates(booking.reference)
    return {
        "sent": True,
        "delivery_confirmed": result.status == "delivered",
        "status": result.status,
        "instruction": "Tell the caller a text is on its way and that they will get updates by text. Do not say it "
        "was delivered.",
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
    ctx.state.handoff_reason = args.reason
    ctx.request_end("handoff")
    return {
        "available": True,
        "instruction": "Tell the caller in one sentence that you are transferring them to a person now and that "
        "their details will be passed on. Do not say emergency services have been contacted.",
    }


# --------------------------------------------------------------------------- GPS location sharing

LOCATION_WAIT_S = 20.0
CONSENT_WINDOW_S = 30.0


class LocationLinkArgs(ToolArgs):
    caller_consented: bool = Field(description="True only if the caller just agreed to receive the text message.")


async def send_location_link(args: LocationLinkArgs, ctx: ToolContext) -> dict[str, Any]:
    links, sms, origin = ctx.services.links, ctx.services.sms, ctx.settings.public_origin
    if links is None or sms is None or origin is None:
        return {
            "performed": False,
            "sent": False,
            "reason": "sms_not_available",
            "instruction": "Text messages are not available on this line. Ask for a landmark, cross street, "
            "exit number or ZIP code instead.",
        }
    if not args.caller_consented:
        return {"performed": False, "sent": False, "reason": "no_consent", "instruction": "Ask the caller first."}
    # The caller's own recent words must be a yes; the model's claim is not consent.
    said = await _wait_for_speech(ctx, time.time() - CONSENT_WINDOW_S, is_affirmative)
    if said is None:
        return {
            "performed": False,
            "sent": False,
            "reason": "caller_did_not_agree",
            "instruction": "Ask the caller whether they want a text with a link to share their location, and wait "
            "for a clear yes.",
        }
    token = await links.create(ctx.state.call_sid)
    minutes = ctx.settings.location_link_ttl_seconds // 60
    body = (
        f"RescueRoute (demo): tap to share your location once with your call: {origin}/l/{token} "
        f"Link expires in {minutes} min. Reply STOP to opt out."
    )
    failed = {
        "performed": False,
        "sent": False,
        "reason": "sms_failed",
        "instruction": "The text could not be sent. Apologise and ask for a landmark, cross street or ZIP code.",
    }
    notifications = ctx.services.notifications
    if notifications is not None:  # logged, idempotent, delivery-tracked
        result = await notifications.send(
            kind="location_link",
            call_sid=ctx.state.call_sid,
            body=body,
            idempotency_key=f"sms:location_link:{ctx.state.call_sid}:{token[:12]}",
        )
        if result.status == "failed":
            return failed
        message_status = result.status
    else:
        try:
            message_status = (await sms.send_to_caller(ctx.state.call_sid, body)).status
        except SmsError:
            return failed
    ctx.state.sms_consent = True
    return {
        "sent": True,
        "delivery_confirmed": False,
        "message_status": message_status,
        "instruction": "Tell the caller a text is on its way: open the link and tap Share. Then check for the shared "
        "location. Do not say it was delivered.",
    }


async def check_shared_location(args: NoArgs, ctx: ToolContext) -> dict[str, Any]:
    links = ctx.services.links
    if links is None:
        raise ToolError("not_available", "Location sharing is not available on this line.")
    deadline = time.monotonic() + LOCATION_WAIT_S
    shared = await links.shared(ctx.state.call_sid)
    while shared is None and time.monotonic() < deadline:
        await asyncio.sleep(1.0)
        shared = await links.shared(ctx.state.call_sid)
    if shared is None:
        return {
            "status": "not_received_yet",
            "instruction": "Nothing has been shared yet. Ask whether the text arrived and they tapped Share; you can "
            "check again, or ask them to describe where they are.",
        }
    center = (ctx.settings.demo_region_lat, ctx.settings.demo_region_lon)
    distance = haversine_km(shared.latitude, shared.longitude, *center)
    if distance > ctx.settings.service_area_km:
        return {
            "status": "outside_service_area",
            "instruction": "The shared position is outside the demonstration service area. Explain that this demo "
            "cannot send help there.",
        }
    try:
        label = await ctx.services.geocoder.reverse(shared.latitude, shared.longitude)
    except GeocodingError:
        label = None
    candidate = LocationCandidate(
        candidate_id="L1",
        label=label or "the position shared from your phone",
        latitude=shared.latitude,
        longitude=shared.longitude,
        kind="gps",
        precision="exact" if shared.accuracy_m <= 100 else "area",
        distance_from_region_km=round(distance, 1),
        source="gps_link",
        accuracy_m=round(shared.accuracy_m),
    )
    ctx.state.location_candidates = [candidate]
    result: dict[str, Any] = {
        "status": "received",
        "candidates": [{"candidate_id": "L1", "label": candidate.label, "precision": candidate.precision}],
        "accuracy_m": candidate.accuracy_m,
        "instruction": "Read the nearest address back to the caller and ask them to confirm it before using it.",
    }
    if candidate.precision == "area":
        result["instruction"] += " The phone's position is approximate: also ask for a landmark or the street."
    return result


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
                "send_location_link",
                "Text the caller a one-time link to share their phone's GPS position. Only after they agree.",
                LocationLinkArgs,
                send_location_link,
                side_effect=True,
                precondition=wf.not_in_emergency,
                timeout_s=15.0,
            ),
            ToolSpec(
                "check_shared_location",
                "Check whether the caller has shared their position through the link (waits up to 20 seconds).",
                NoArgs,
                check_shared_location,
                precondition=wf.not_in_emergency,
                timeout_s=LOCATION_WAIT_S + 8,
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
                "Status of this call's booking, or of a returning caller's verified booking.",
                NoArgs,
                get_booking_status,
                precondition=wf.has_booking,
            ),
            ToolSpec(
                "cancel_booking",
                "Cancel this call's (or a verified returning caller's) booking when the caller clearly asks to.",
                CancelArgs,
                cancel_booking,
                side_effect=True,
                precondition=wf.has_booking,
            ),
            ToolSpec(
                "lookup_booking",
                "Find an earlier booking by the reference a returning caller reads out (same phone number only).",
                LookupArgs,
                lookup_booking,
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
