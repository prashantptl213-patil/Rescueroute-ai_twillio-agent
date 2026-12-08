"""Outbound call trigger: guards, the Twilio request, and the answered call's webhook."""

from __future__ import annotations

import secrets

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.utils.privacy import mask_phone
from tests.conftest import make_settings
from tests.integration.test_health import services_up
from tests.integration.test_voice_webhook import VOICE_SETTINGS, _post, _redis_hash
from tests.twilio_helpers import TEST_NUMBER, new_call_sid, voice_params

TOKEN = "operator-token-" + "o" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def _number() -> str:
    # A fresh number per test, so rate-limit counters from earlier runs never interfere.
    return "+1555" + "".join(secrets.choice("0123456789") for _ in range(7))


def _client(allowed: list[str], **overrides) -> tuple[TestClient, list[str]]:
    settings = make_settings(
        **{
            **VOICE_SETTINGS,
            "twilio_phone_number": TEST_NUMBER,
            "google_api_key": "test-key",
            "dashboard_token": TOKEN,
            "enable_outbound_calls": True,
            "outbound_call_allowlist": ",".join(allowed),
            **overrides,
        }
    )
    app = create_app(settings)
    dialled: list[str] = []

    def fake_dialer(_settings, to: str) -> str:
        dialled.append(to)
        return new_call_sid()

    app.state.outbound_dialer = fake_dialer
    return TestClient(app), dialled


def test_allowlist_is_required_and_validated() -> None:
    with pytest.raises(ValueError, match="OUTBOUND_CALL_ALLOWLIST"):
        make_settings(enable_outbound_calls=True)
    with pytest.raises(ValueError, match=r"E.164"):
        make_settings(outbound_call_allowlist="+15551234567,0091 98765")
    settings = make_settings(outbound_call_allowlist=" +15551234567 , +919812345678 ")
    assert settings.outbound_numbers == {"+15551234567", "+919812345678"}


@pytest.mark.integration
@services_up
def test_outbound_call_guards_and_success() -> None:
    allowed = _number()
    client, dialled = _client([allowed], caller_rate_limit=2)
    with client:
        url = "/api/calls/outbound"
        assert client.post(url, json={"to": allowed}).status_code == 401
        assert client.post(url, json={"to": "not a number"}, headers=AUTH).status_code == 422
        assert client.post(url, json={"to": _number()}, headers=AUTH).status_code == 403  # not on the list
        assert dialled == []

        response = client.post(url, json={"to": allowed}, headers=AUTH)
        assert response.status_code == 202
        body = response.json()
        assert body["call_sid"].startswith("CA") and body["status"] == "ringing"
        assert allowed not in response.text  # number masked in the answer
        assert dialled == [allowed]

        assert client.post(url, json={"to": allowed}, headers=AUTH).status_code == 202
        assert client.post(url, json={"to": allowed}, headers=AUTH).status_code == 429  # per-number limit
        assert len(dialled) == 2


@pytest.mark.integration
@services_up
def test_outbound_calls_are_off_by_default() -> None:
    client, dialled = _client([_number()], enable_outbound_calls=False, outbound_call_allowlist="")
    with client:
        assert client.post("/api/calls/outbound", json={"to": _number()}, headers=AUTH).status_code == 404
    assert dialled == []


@pytest.mark.integration
@services_up
def test_twilio_failure_is_reported_without_details() -> None:
    allowed = _number()
    client, _ = _client([allowed])

    def broken(_settings, _to: str) -> str:
        raise RuntimeError("Twilio said no: secret detail")

    client.app.state.outbound_dialer = broken  # type: ignore[attr-defined]
    with client:
        response = client.post("/api/calls/outbound", json={"to": allowed}, headers=AUTH)
    assert response.status_code == 502
    assert "secret detail" not in response.text


@pytest.mark.integration
@services_up
def test_answered_outbound_call_treats_the_person_we_rang_as_the_caller() -> None:
    settings = make_settings(**VOICE_SETTINGS)
    client = TestClient(create_app(settings))
    sid = new_call_sid()
    person = "+919812341234"
    # On a call we placed, Twilio sends our number as From and the person as To.
    params = voice_params(sid, From=TEST_NUMBER, To=person, Direction="outbound-api", CallStatus="in-progress")
    with client:
        assert _post(client, settings, "/voice/incoming", params).status_code == 200
    data = _redis_hash(sid)
    assert data["from_masked"] == mask_phone(person) and data["from_masked"].endswith("1234")
    assert data["to"] == TEST_NUMBER
    assert person not in data.values()
