"""Deterministic workflow: which stage a call is in, what comes next, and what each tool may do now.

The model chooses *which* tool to call and *when*; this module decides
whether that is allowed. Preconditions are checked by the tool executor
before a handler runs, so the model cannot skip safety screening, location
confirmation or the caller's explicit booking confirmation.
"""

from __future__ import annotations

from collections.abc import Callable

from app.agent.state import CallState, SafetyStatus, WorkflowStage

Precondition = Callable[[CallState], str | None]  # returns why the tool is not allowed now, or None


def derive_stage(state: CallState) -> WorkflowStage:
    if state.handoff_requested:
        return WorkflowStage.HANDOFF
    if state.safety is SafetyStatus.UNSAFE:
        return WorkflowStage.EMERGENCY
    if state.booking_status == "CANCELLED":
        return WorkflowStage.CANCELLED
    if state.booking_reference:
        return WorkflowStage.BOOKED
    if state.safety is SafetyStatus.UNKNOWN:
        return WorkflowStage.SAFETY
    if state.service_category is None:
        return WorkflowStage.ISSUE
    if not state.vehicle.complete:
        return WorkflowStage.VEHICLE
    if not state.location_confirmed:
        return WorkflowStage.LOCATION
    if state.quote is None:
        return WorkflowStage.QUOTE if state.providers else WorkflowStage.PROVIDERS
    return WorkflowStage.CONFIRMATION


NEXT_STEP: dict[WorkflowStage, str] = {
    WorkflowStage.SAFETY: "Find out whether the caller is safe and not in immediate danger, then record it.",
    WorkflowStage.ISSUE: "Find out what is wrong with the vehicle and classify the service needed.",
    WorkflowStage.VEHICLE: "Ask for the vehicle make and model (colour helps the provider find them).",
    WorkflowStage.LOCATION: "Get the caller's location, look it up, read the match back and get it confirmed.",
    WorkflowStage.PROVIDERS: "Search for available providers for the confirmed location and service.",
    WorkflowStage.QUOTE: "Generate a quote for the best provider (or the one the caller prefers).",
    WorkflowStage.CONFIRMATION: (
        "Explain the provider, price and arrival estimate (simulated), then ask the caller to say yes or press 1 "
        "to book. Only after a clear yes, record the confirmation and create the booking."
    ),
    WorkflowStage.BOOKED: "Give the booking reference, offer an SMS confirmation, and ask if they need anything else.",
    WorkflowStage.EMERGENCY: (
        "Do not continue the booking. Tell the caller to get to safety and call the emergency number now."
    ),
    WorkflowStage.HANDOFF: "Tell the caller they are being transferred to a person.",
    WorkflowStage.CANCELLED: "Confirm the cancellation and ask if they need anything else.",
}


def next_step(state: CallState) -> str:
    return NEXT_STEP[derive_stage(state)]


# --------------------------------------------------------------------------- preconditions


def not_in_emergency(state: CallState) -> str | None:
    if state.safety is SafetyStatus.UNSAFE:
        return "The caller reported immediate danger. Resolve safety first (record it again once they are safe)."
    return None


def _all(*checks: Precondition) -> Precondition:
    def check(state: CallState) -> str | None:
        for c in checks:
            reason = c(state)
            if reason:
                return reason
        return None

    return check


def safety_checked(state: CallState) -> str | None:
    if state.safety is SafetyStatus.UNKNOWN:
        return "Safety has not been checked yet. Ask whether the caller is safe first."
    return None


def has_service(state: CallState) -> str | None:
    return None if state.service_category else "The service needed is not known yet. Classify the request first."


def has_location(state: CallState) -> str | None:
    return None if state.location_confirmed else "The location has not been confirmed by the caller yet."


def has_location_candidates(state: CallState) -> str | None:
    return None if state.location_candidates else "Look the location up first; there is nothing to confirm."


def has_providers(state: CallState) -> str | None:
    return None if state.providers else "Search for available providers first."


def has_vehicle(state: CallState) -> str | None:
    return None if state.vehicle.complete else "The vehicle make is not known yet. Ask for it first."


def has_quote(state: CallState) -> str | None:
    return None if state.quote else "There is no current quote. Generate one first."


def has_confirmation(state: CallState) -> str | None:
    if state.quote is None:
        return "There is no current quote."
    if state.confirmation is None or state.confirmation.quote_id != state.quote.quote_id:
        return "The caller has not confirmed this quote yet. Ask for a clear yes first."
    return None


def not_booked(state: CallState) -> str | None:
    if state.booking_reference and state.booking_status != "CANCELLED":
        return f"This call already has booking {state.booking_reference}."
    return None


def has_booking(state: CallState) -> str | None:
    if state.booking_reference or state.linked_booking_reference:
        return None
    return "There is no booking on this call. A returning caller can give their booking reference."


PROVIDER_SEARCH = _all(not_in_emergency, safety_checked, has_service, has_location)
PROVIDER_DETAIL = _all(not_in_emergency, has_providers, has_location)
QUOTING = _all(not_in_emergency, safety_checked, has_service, has_vehicle, has_location, has_providers, not_booked)
CONFIRMING = _all(not_in_emergency, has_quote, not_booked)
BOOKING = _all(not_in_emergency, has_confirmation, not_booked)
LOCATION_CONFIRM = _all(not_in_emergency, has_location_candidates)
