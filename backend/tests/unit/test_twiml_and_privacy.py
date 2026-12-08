"""Phase 1: TwiML content and caller privacy helpers."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest
from pydantic import ValidationError

from app.schemas.twilio import STATUS_RANK, StatusCallback, VoiceWebhook
from app.utils.privacy import mask_phone
from app.voice.twilio_webhook import failure_twiml, greeting_twiml
from tests.twilio_helpers import new_call_sid, status_params, voice_params


def test_greeting_twiml_discloses_ai_demo_and_safety_then_hangs_up() -> None:
    root = ET.fromstring(str(greeting_twiml()))  # noqa: S314 - parsing our own output
    assert root.tag == "Response"
    says = " ".join(el.text or "" for el in root.iter("Say"))
    assert "A.I." in says
    assert "demonstration" in says
    assert "no real vehicle" in says
    assert "emergency" in says
    assert list(root)[-1].tag == "Hangup"


def test_failure_twiml_is_valid_and_mentions_emergency() -> None:
    root = ET.fromstring(str(failure_twiml()))  # noqa: S314
    assert "emergency" in root.find("Say").text  # type: ignore[union-attr, operator]
    assert root.find("Hangup") is not None


@pytest.mark.parametrize(
    ("raw", "masked"),
    [
        ("+15557654321", "+1******4321"),
        ("+447700900123", "+4*******0123"),
        ("anonymous", "anonymous"),
        ("", ""),
        (None, None),
        ("123", "***"),
    ],
)
def test_mask_phone(raw, masked) -> None:
    assert mask_phone(raw) == masked


def test_voice_webhook_parses_twilio_fields() -> None:
    sid = new_call_sid()
    call = VoiceWebhook.model_validate(voice_params(sid))
    assert call.call_sid == sid
    assert call.from_number == "+15557654321"
    assert call.caller_state == "IL"


@pytest.mark.parametrize("bad_sid", ["CA123", "XX" + "0" * 32, ""])
def test_voice_webhook_rejects_malformed_call_sid(bad_sid) -> None:
    with pytest.raises(ValidationError):
        VoiceWebhook.model_validate(voice_params(bad_sid))


def test_status_callback_rejects_unknown_status() -> None:
    with pytest.raises(ValidationError):
        StatusCallback.model_validate(status_params(new_call_sid(), "exploded"))


def test_terminal_statuses_rank_highest() -> None:
    assert STATUS_RANK["completed"] > STATUS_RANK["in-progress"] > STATUS_RANK["ringing"]
