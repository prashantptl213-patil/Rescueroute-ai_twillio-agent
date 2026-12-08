"""Builders for signed mock Twilio webhook requests."""

from __future__ import annotations

import secrets

from twilio.request_validator import HMAC_SHA1, RequestValidator

from app.config import Settings

TEST_AUTH_TOKEN = "test_auth_token_0123456789abcdef"
TEST_ACCOUNT_SID = "AC" + "a" * 32
TEST_PUBLIC_URL = "https://rescue.test.example"
TEST_NUMBER = "+15550001111"
CALLER_NUMBER = "+15557654321"


def new_call_sid() -> str:
    return "CA" + secrets.token_hex(16)


def voice_params(call_sid: str, **overrides: str) -> dict[str, str]:
    params = {
        "CallSid": call_sid,
        "AccountSid": TEST_ACCOUNT_SID,
        "From": CALLER_NUMBER,
        "To": TEST_NUMBER,
        "CallStatus": "ringing",
        "Direction": "inbound",
        "FromCity": "SPRINGFIELD",
        "FromState": "IL",
        "FromCountry": "US",
        "ApiVersion": "2010-04-01",
    }
    params.update(overrides)
    return params


def status_params(call_sid: str, status: str, **overrides: str) -> dict[str, str]:
    params = {"CallSid": call_sid, "AccountSid": TEST_ACCOUNT_SID, "CallStatus": status}
    params.update(overrides)
    return params


def sign(settings: Settings, path: str, params: dict[str, str], *, token: str | None = None) -> str:
    key = token or settings.twilio_auth_token.get_secret_value()  # type: ignore[union-attr]
    return RequestValidator(key).compute_signature(settings.public_origin + path, params, HMAC_SHA1)
