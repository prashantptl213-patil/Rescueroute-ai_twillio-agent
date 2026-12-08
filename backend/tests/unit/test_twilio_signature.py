"""Phase 1: Twilio webhook signature validation."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from twilio.request_validator import HMAC_SHA256, RequestValidator

from app.voice.twilio_signature import is_valid_signature, public_request_url
from tests.conftest import make_settings
from tests.twilio_helpers import TEST_AUTH_TOKEN, TEST_PUBLIC_URL, new_call_sid, sign, voice_params

SHARED_KEY = "shared_key_secret_value_9876543210"


@pytest.fixture
def settings():
    return make_settings(
        twilio_auth_token=TEST_AUTH_TOKEN, public_base_url=TEST_PUBLIC_URL, twilio_webhook_shared_key=SHARED_KEY
    )


def _url(settings) -> str:
    return settings.public_origin + "/voice/incoming"


def test_valid_sha1_signature(settings) -> None:
    params = voice_params(new_call_sid())
    assert is_valid_signature(settings, _url(settings), params, sign(settings, "/voice/incoming", params), None)


def test_signature_with_wrong_token_rejected(settings) -> None:
    params = voice_params(new_call_sid())
    bad = sign(settings, "/voice/incoming", params, token="not_the_real_token")
    assert not is_valid_signature(settings, _url(settings), params, bad, None)


def test_tampered_parameter_rejected(settings) -> None:
    params = voice_params(new_call_sid())
    signature = sign(settings, "/voice/incoming", params)
    params["From"] = "+19998887777"
    assert not is_valid_signature(settings, _url(settings), params, signature, None)


def test_signature_for_other_url_rejected(settings) -> None:
    params = voice_params(new_call_sid())
    signature = sign(settings, "/voice/status", params)
    assert not is_valid_signature(settings, _url(settings), params, signature, None)


@pytest.mark.parametrize("signature", [None, ""])
def test_missing_signature_rejected(settings, signature) -> None:
    assert not is_valid_signature(settings, _url(settings), voice_params(new_call_sid()), signature, None)


def test_sha256_shared_key_mode(settings) -> None:
    params = voice_params(new_call_sid())
    signature = RequestValidator(SHARED_KEY).compute_signature(_url(settings), params, HMAC_SHA256)
    header = "key=webhooks_sharedkey_abc,algorithm=HMAC_SHA256"
    assert is_valid_signature(settings, _url(settings), params, signature, header)
    # The same signature is not accepted as a legacy Auth Token signature.
    assert not is_valid_signature(settings, _url(settings), params, signature, None)


def test_sha256_without_shared_key_rejected() -> None:
    settings = make_settings(twilio_auth_token=TEST_AUTH_TOKEN, public_base_url=TEST_PUBLIC_URL)
    params = voice_params(new_call_sid())
    signature = RequestValidator(SHARED_KEY).compute_signature(_url(settings), params, HMAC_SHA256)
    assert not is_valid_signature(settings, _url(settings), params, signature, "algorithm=HMAC_SHA256")


def test_public_url_ignores_internal_host_and_keeps_query(settings) -> None:
    # What the app sees behind a proxy: an internal http URL.
    request = SimpleNamespace(url=SimpleNamespace(path="/voice/incoming", query="attempt=2"))
    assert public_request_url(settings, request) == f"{TEST_PUBLIC_URL}/voice/incoming?attempt=2"
