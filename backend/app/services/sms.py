"""Text messages to the caller through Twilio Messaging.

The caller's full number is never stored: it is read from Twilio's own record
of the call at the moment a message is sent. Message bodies are not logged.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol

from twilio.rest import Client

from app.config import Settings
from app.utils.logging import get_logger

log = get_logger("app.services.sms")


class SmsError(Exception):
    """The message could not be handed to Twilio."""


@dataclass(frozen=True)
class SentMessage:
    sid: str
    status: str  # Twilio's initial status, usually "queued" or "accepted": not delivered yet


class SmsSender(Protocol):
    async def send_to_caller(self, call_sid: str, body: str) -> SentMessage: ...


class TwilioSmsSender:
    def __init__(self, settings: Settings, client: Client | None = None) -> None:
        if not (settings.twilio_account_sid and settings.twilio_auth_token and settings.twilio_phone_number):
            raise ValueError("SMS needs TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_PHONE_NUMBER")
        self._client = client or Client(settings.twilio_account_sid, settings.twilio_auth_token.get_secret_value())
        self._from = settings.twilio_phone_number
        origin = settings.public_origin
        self._status_callback = f"{origin}/sms/status" if origin else None

    async def send_to_caller(self, call_sid: str, body: str) -> SentMessage:
        def _send() -> SentMessage:
            record = self._client.calls(call_sid).fetch()
            # On a call we placed (outbound trigger) the person is "to"; on an incoming call, "from".
            to = record.to if str(record.direction or "").startswith("outbound") else record.from_
            if not to or not to.startswith("+"):
                raise SmsError("caller number not available")
            kwargs = {"to": to, "from_": self._from, "body": body}
            if self._status_callback:
                kwargs["status_callback"] = self._status_callback
            message = self._client.messages.create(**kwargs)
            return SentMessage(sid=message.sid, status=str(message.status))

        try:
            # The Twilio SDK is synchronous; keep it off the event loop.
            sent = await asyncio.wait_for(asyncio.to_thread(_send), timeout=10)
        except SmsError:
            raise
        except Exception as exc:
            log.warning("sms.send_failed", call_sid=call_sid, error_type=type(exc).__name__)
            raise SmsError(type(exc).__name__) from exc
        log.info("sms.sent", call_sid=call_sid, message_sid=sent.sid, status=sent.status)
        return sent
