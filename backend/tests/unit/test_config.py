"""Phase 0: configuration validation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from tests.conftest import make_settings

STRONG_TOKEN = "x" * 43
VALID_SID = "AC" + "0" * 32


def test_defaults_are_safe() -> None:
    s = make_settings()
    assert s.demo_mode is True
    assert s.enable_sms is False
    assert s.enable_human_handoff is False
    assert s.gemini_live_model == "gemini-4-live"
    assert s.max_call_duration_seconds == 600


def test_plain_postgres_url_is_switched_to_asyncpg() -> None:
    s = make_settings(database_url="postgresql://u:p@db:5432/x")
    assert s.database_url.get_secret_value() == "postgresql+asyncpg://u:p@db:5432/x"


def test_secrets_are_not_in_repr() -> None:
    s = make_settings(google_api_key="AIzaSECRETVALUE", dashboard_token=STRONG_TOKEN)
    text = repr(s)
    assert "AIzaSECRETVALUE" not in text
    assert STRONG_TOKEN not in text
    assert "rescue_dev_password" not in text


def test_public_url_whitespace_is_stripped_and_ws_url_derived() -> None:
    s = make_settings(public_base_url="  https://abc.ngrok-free.dev/ ")
    assert s.public_origin == "https://abc.ngrok-free.dev"
    assert s.public_ws_origin == "wss://abc.ngrok-free.dev"


def test_public_url_must_be_an_origin() -> None:
    with pytest.raises(ValidationError):
        make_settings(public_base_url="https://abc.example.com/voice/incoming")


def test_empty_values_count_as_missing() -> None:
    s = make_settings(google_api_key="", twilio_auth_token="")
    assert s.google_api_key is None
    assert "GOOGLE_API_KEY" in s.missing_for("gemini")


def test_short_dashboard_token_rejected() -> None:
    with pytest.raises(ValidationError, match="DASHBOARD_TOKEN"):
        make_settings(dashboard_token="short")


@pytest.mark.parametrize("sid", ["AB" + "0" * 32, "AC123"])
def test_twilio_sid_shape(sid: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(twilio_account_sid=sid)


@pytest.mark.parametrize("number", ["5551234567", "+1-555-123-4567", "+12"])
def test_phone_numbers_must_be_e164(number: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(twilio_phone_number=number)


def test_production_requires_credentials() -> None:
    with pytest.raises(ValidationError, match="production requires"):
        make_settings(app_env="production")


def test_production_accepts_complete_config() -> None:
    s = make_settings(
        app_env="production",
        google_api_key="AIza" + "k" * 35,
        twilio_account_sid=VALID_SID,
        twilio_auth_token="t" * 32,
        twilio_phone_number="+15551234567",
        public_base_url="https://rescue.example.com",
        dashboard_token=STRONG_TOKEN,
    )
    assert s.missing_for("voice") == []


def test_handoff_requires_number() -> None:
    with pytest.raises(ValidationError, match="HUMAN_HANDOFF_NUMBER"):
        make_settings(enable_human_handoff=True)


def test_feature_report_lists_names_not_values() -> None:
    s = make_settings(google_api_key="AIza" + "k" * 35)
    report = s.feature_report()
    assert report["gemini"]["configured"] is True
    assert report["voice"]["configured"] is False
    assert "AIza" not in str(report)
