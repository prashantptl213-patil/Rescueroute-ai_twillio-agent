"""Changing a live call through the Twilio REST API.

Used when the media stream cannot continue (for example Gemini is
unavailable): the call is redirected to TwiML that apologises and hangs up,
so the caller is never left in silence.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from twilio.rest import Client

from app.config import Settings
from app.utils.logging import get_logger

log = get_logger("app.voice.call_control")

CallRedirector = Callable[[Settings, str, str], Awaitable[bool]]


async def redirect_call(settings: Settings, call_sid: str, twiml: str) -> bool:
    """Replace the call's current TwiML. Returns False if it could not be done."""
    if not (settings.twilio_account_sid and settings.twilio_auth_token):
        log.warning("call_control.not_configured")
        return False

    def _update() -> None:
        client = Client(settings.twilio_account_sid, settings.twilio_auth_token.get_secret_value())  # type: ignore[union-attr]
        client.calls(call_sid).update(twiml=twiml)

    try:
        # The Twilio SDK is synchronous; keep it off the event loop.
        await asyncio.wait_for(asyncio.to_thread(_update), timeout=10)
    except Exception as exc:  # noqa: BLE001 - best effort; the caller may already have hung up
        log.warning("call_control.redirect_failed", call_sid=call_sid, error_type=type(exc).__name__)
        return False
    log.info("call_control.redirected", call_sid=call_sid)
    return True
