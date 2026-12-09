"""Phase 1: Twilio voice webhooks end to end through the FastAPI app.

Requests are signed exactly as Twilio signs them. Tests that read Redis
are skipped when Redis is not reachable.
"""

from __future__ import annotations

import asyncio
import json
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from redis.asyncio import Redis

from app.main import create_app
from app.voice.call_lifecycle import ACTIVE_CALLS_KEY, call_key, transcript_key
from tests.conftest import TEST_REDIS_URL, make_settings
from tests.integration.test_health import services_up
from tests.twilio_helpers import (
    TEST_ACCOUNT_SID,
    TEST_AUTH_TOKEN,
    TEST_PUBLIC_URL,
    new_call_sid,
    sign,
    status_params,
    voice_params,
)

VOICE_SETTINGS = {
    "twilio_auth_token": TEST_AUTH_TOKEN,
    "twilio_account_sid": TEST_ACCOUNT_SID,
    "public_base_url": TEST_PUBLIC_URL,
}


def _client(**overrides) -> tuple[TestClient, object]:
    settings = make_settings(**{**VOICE_SETTINGS, **overrides})
    return TestClient(create_app(settings)), settings


def _post(client: TestClient, settings, path: str, params: dict[str, str], signature: str | None = "auto"):
    headers = {}
    if signature == "auto":
        headers["X-Twilio-Signature"] = sign(settings, path, params)
    elif signature is not None:
        headers["X-Twilio-Signature"] = signature
    return client.post(path, data=params, headers=headers)


def _redis_hash(call_sid: str) -> dict[str, str]:
    async def read() -> dict[str, str]:
        redis = Redis.from_url(TEST_REDIS_URL, decode_responses=True)
        try:
            return await redis.hgetall(call_key(call_sid))
        finally:
            await redis.aclose()

    return asyncio.run(read())


def _transcript(call_sid: str) -> list[dict]:
    async def read() -> list[dict]:
        redis = Redis.from_url(TEST_REDIS_URL, decode_responses=True)
        try:
            return [json.loads(x) for x in await redis.lrange(transcript_key(call_sid), 0, -1)]
        finally:
            await redis.aclose()

    return asyncio.run(read())


def _in_active_set(call_sid: str) -> bool:
    async def read() -> bool:
        redis = Redis.from_url(TEST_REDIS_URL, decode_responses=True)
        try:
            return await redis.zscore(ACTIVE_CALLS_KEY, call_sid) is not None
        finally:
            await redis.aclose()

    return asyncio.run(read())


# --------------------------------------------------------------------------- security


def test_signed_incoming_call_returns_greeting_twiml() -> None:
    # Phase 1 pipeline; Redis being down must not matter.
    client, settings = _client(voice_pipeline="greeting", redis_url="redis://127.0.0.1:1/0")
    with client:
        r = _post(client, settings, "/voice/incoming", voice_params(new_call_sid()))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/xml")
    root = ET.fromstring(r.text)  # noqa: S314
    assert root.tag == "Response"
    assert "reached our server successfully" in r.text
    assert root.find("Hangup") is not None


def test_media_stream_pipeline_without_redis_apologises() -> None:
    # No token can be issued, so the call must not be bridged.
    client, settings = _client(google_api_key="AIza" + "k" * 35, redis_url="redis://127.0.0.1:1/0")
    with client:
        r = _post(client, settings, "/voice/incoming", voice_params(new_call_sid()))
    assert "technical problem" in r.text
    assert "<Connect>" not in r.text


def test_unsigned_request_rejected() -> None:
    client, settings = _client()
    with client:
        r = _post(client, settings, "/voice/incoming", voice_params(new_call_sid()), signature=None)
    assert r.status_code == 403
    assert "<Response>" not in r.text


def test_forged_signature_rejected() -> None:
    client, settings = _client()
    params = voice_params(new_call_sid())
    with client:
        r = _post(client, settings, "/voice/incoming", params, signature=sign(settings, "/x", params))
    assert r.status_code == 403


def test_signature_from_other_twilio_account_rejected() -> None:
    client, settings = _client()
    params = voice_params(new_call_sid(), AccountSid="AC" + "b" * 32)
    with client:
        r = _post(client, settings, "/voice/incoming", params)
    assert r.status_code == 403


def test_unconfigured_voice_returns_503() -> None:
    client, _ = _client(public_base_url=None)
    with client:
        r = client.post("/voice/incoming", data=voice_params(new_call_sid()), headers={"X-Twilio-Signature": "x"})
    assert r.status_code == 503


def test_signed_but_malformed_params_get_apology_twiml() -> None:
    client, settings = _client()
    with client:
        r = _post(client, settings, "/voice/incoming", voice_params("CA-not-a-sid"))
    assert r.status_code == 200
    assert "technical problem" in r.text


def test_oversized_body_rejected() -> None:
    client, settings = _client()
    params = voice_params(new_call_sid(), Padding="x" * 70_000)
    with client:
        r = _post(client, settings, "/voice/incoming", params)
    assert r.status_code == 413


def test_status_callback_requires_signature() -> None:
    client, settings = _client()
    with client:
        r = _post(client, settings, "/voice/status", status_params(new_call_sid(), "completed"), signature=None)
    assert r.status_code == 403


def test_status_callback_returns_503_when_redis_down_so_twilio_retries() -> None:
    client, settings = _client(redis_url="redis://127.0.0.1:1/0")
    with client:
        r = _post(client, settings, "/voice/status", status_params(new_call_sid(), "completed"))
    assert r.status_code == 503


# --------------------------------------------------------------------------- lifecycle (Redis)


@pytest.mark.integration
@services_up
def test_incoming_call_is_recorded_with_masked_number() -> None:
    client, settings = _client()
    sid = new_call_sid()
    with client:
        assert _post(client, settings, "/voice/incoming", voice_params(sid)).status_code == 200
    data = _redis_hash(sid)
    assert data["status"] == "ringing"
    assert data["from_masked"] == "+1******4321"
    assert "+15557654321" not in data.values()
    assert data["caller_state"] == "IL"
    assert _in_active_set(sid)


@pytest.mark.integration
@services_up
def test_status_progression_and_out_of_order_callbacks() -> None:
    client, settings = _client()
    sid = new_call_sid()
    with client:
        _post(client, settings, "/voice/incoming", voice_params(sid))
        assert _post(client, settings, "/voice/status", status_params(sid, "in-progress")).status_code == 204
        r = _post(client, settings, "/voice/status", status_params(sid, "completed", CallDuration="42"))
        assert r.status_code == 204
        # A late "ringing" callback must not move the call backwards.
        _post(client, settings, "/voice/status", status_params(sid, "ringing"))
    data = _redis_hash(sid)
    assert data["status"] == "completed"
    assert data["duration_seconds"] == "42"
    assert not _in_active_set(sid)


@pytest.mark.integration
@services_up
def test_calls_are_isolated_by_call_sid() -> None:
    client, settings = _client()
    first, second = new_call_sid(), new_call_sid()
    with client:
        _post(client, settings, "/voice/incoming", voice_params(first))
        _post(client, settings, "/voice/incoming", voice_params(second, From="+15550009999"))
        _post(client, settings, "/voice/status", status_params(first, "completed"))
    assert _redis_hash(first)["status"] == "completed"
    assert _redis_hash(second)["status"] == "ringing"
    assert _redis_hash(second)["from_masked"] == "+1******9999"
