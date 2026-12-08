"""Validated views of Twilio Voice webhook parameters.

Twilio posts ``application/x-www-form-urlencoded`` bodies with PascalCase keys.
Only the fields this application uses are modelled; unknown keys are ignored.
Reference: https://www.twilio.com/docs/voice/twiml#request-parameters
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

CALL_SID_PATTERN = r"^CA[0-9a-fA-F]{32}$"
ACCOUNT_SID_PATTERN = r"^AC[0-9a-fA-F]{32}$"

CallStatus = Literal[
    "queued", "initiated", "ringing", "in-progress", "completed", "busy", "failed", "no-answer", "canceled"
]

TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "busy", "failed", "no-answer", "canceled"})

# Twilio does not guarantee callback order, so a status is only applied if it
# is not "earlier" than the stored one.
STATUS_RANK: dict[str, int] = {
    "queued": 0,
    "initiated": 1,
    "ringing": 2,
    "in-progress": 3,
    **dict.fromkeys(TERMINAL_STATUSES, 4),
}


class _TwilioForm(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore", str_strip_whitespace=True)


class VoiceWebhook(_TwilioForm):
    """Parameters sent to the voice URL when a call arrives."""

    call_sid: str = Field(alias="CallSid", pattern=CALL_SID_PATTERN)
    account_sid: str = Field(alias="AccountSid", pattern=ACCOUNT_SID_PATTERN)
    from_number: str | None = Field(default=None, alias="From", max_length=64)
    to_number: str | None = Field(default=None, alias="To", max_length=64)
    call_status: CallStatus = Field(default="ringing", alias="CallStatus")
    direction: str | None = Field(default=None, alias="Direction", max_length=32)
    caller_city: str | None = Field(default=None, alias="FromCity", max_length=128)
    caller_state: str | None = Field(default=None, alias="FromState", max_length=64)
    caller_country: str | None = Field(default=None, alias="FromCountry", max_length=8)


class StatusCallback(_TwilioForm):
    """Parameters sent to the status callback URL when a call's state changes."""

    call_sid: str = Field(alias="CallSid", pattern=CALL_SID_PATTERN)
    account_sid: str = Field(alias="AccountSid", pattern=ACCOUNT_SID_PATTERN)
    call_status: CallStatus = Field(alias="CallStatus")
    call_duration: int | None = Field(default=None, alias="CallDuration", ge=0)
    sequence_number: int | None = Field(default=None, alias="SequenceNumber", ge=0)
    timestamp: str | None = Field(default=None, alias="Timestamp", max_length=64)
