"""Phase 0: log redaction."""

from __future__ import annotations

from app.utils.logging import REDACTED, redact_secrets


def test_sensitive_keys_are_redacted() -> None:
    event = redact_secrets(None, "info", {"event": "x", "auth_token": "abc", "api_key": "k", "call_sid": "CA1"})
    assert event["auth_token"] == REDACTED
    assert event["api_key"] == REDACTED
    assert event["call_sid"] == "CA1"


def test_credential_shaped_values_are_redacted() -> None:
    event = redact_secrets(
        None,
        "info",
        {
            "event": "connecting to postgresql://rescue:hunter2@db/rescue",
            "header": "Bearer abc.def",
            "nested": {"password": "p", "ok": "AIzaSyA1234567890abcdefghijk"},
        },
    )
    assert "hunter2" not in event["event"]
    assert "abc.def" not in event["header"]
    assert event["nested"]["password"] == REDACTED
    assert "AIza" not in event["nested"]["ok"]


def test_boolean_flags_under_sensitive_keys_are_kept() -> None:
    event = redact_secrets(None, "info", {"event": "x", "has_signature": True, "token_count": 3})
    assert event["has_signature"] is True
    assert event["token_count"] == 3
