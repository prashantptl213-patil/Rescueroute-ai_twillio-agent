"""Browser calls: admission, the WebSocket conversation with a fake Gemini, and how calls end."""

from __future__ import annotations

import json
import secrets

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.main import create_app
from tests.conftest import make_settings
from tests.fakes import FakeLiveFactory
from tests.integration.test_health import services_up
from tests.integration.test_media_stream import (
    media_message,
    receive_until,
    speech_frame,
    start_messages,
    stop_message,
)
from tests.integration.test_voice_webhook import _redis_hash

pytestmark = [pytest.mark.integration, services_up]

ORIGIN = "http://localhost:3000"


def make_client(fake: FakeLiveFactory, **overrides) -> TestClient:
    settings = make_settings(
        **{
            "google_api_key": "AIza" + "k" * 35,
            "frontend_origin": ORIGIN,
            "web_call_rate_limit": 1000,
            # A fresh secret per client: rate-limit counters from earlier test runs never apply.
            "caller_key_secret": secrets.token_urlsafe(16),
            **overrides,
        }
    )
    return TestClient(create_app(settings, live_factory=fake))


def receive_audio(ws, count: int, seen: list[dict]) -> list[dict]:
    """The next ``count`` media frames; every other message (marks, transcript, progress) goes to ``seen``."""
    media: list[dict] = []
    while len(media) < count:
        message = json.loads(ws.receive_text())
        (media if message["event"] == "media" else seen).append(message)
    return media


def admit(client: TestClient, **body) -> dict:
    response = client.post("/api/web-calls", json=body, headers={"Origin": ORIGIN})
    assert response.status_code == 201, response.text
    return response.json()


def test_browser_call_runs_the_same_agent_and_ends_cleanly() -> None:
    fake = FakeLiveFactory(greeting_seconds=0.2, reply_seconds=0.3)
    client = make_client(fake)
    with client:
        config = client.get("/api/web-calls/config").json()
        assert config["enabled"] is True and config["access_code_required"] is False
        call = admit(client)
        assert call["path"] == "/ws/web-call" and call["max_seconds"] == 300
        with client.websocket_connect(call["path"], headers={"Origin": ORIGIN}) as ws:
            for message in start_messages(call["call_sid"], call["token"]):
                ws.send_text(message)
            seen: list[dict] = []
            assert len(receive_audio(ws, 10, seen)) == 10  # the greeting, as 20 ms μ-law frames
            for _ in range(15):
                ws.send_text(media_message(speech_frame()))
            assert len(receive_audio(ws, 15, seen)) == 15  # the reply
            ws.send_text(stop_message())
            seen += receive_until(ws, lambda m: m["event"] == "ended")
            ended = seen[-1]
            assert ended["reason"] == "caller_hangup" and ended["message"] is None
    # The page gets the live transcript (Twilio calls never receive these extra messages).
    transcript = [m for m in seen if m["event"] == "transcript"]
    assert any(m["role"] == "agent" and m["text"] for m in transcript), seen

    instruction = str(fake.sessions[0].config.system_instruction)
    assert "web browser" in instruction  # the agent knows there is no phone number
    data = _redis_hash(call["call_sid"])
    assert data["direction"] == "web" and data["from_masked"] == "Web caller"
    assert data["status"] == "completed" and data["end_reason"] == "caller_hangup"


def _refused(client: TestClient, call_sid: str, token: str) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/ws/web-call", headers={"Origin": ORIGIN}) as ws,
    ):
        for message in start_messages(call_sid, token):
            ws.send_text(message)
        ws.receive_text()


def test_token_is_required_and_single_use() -> None:
    client = make_client(FakeLiveFactory())
    with client:
        _refused(client, admit(client)["call_sid"], "wrong-token")
        call = admit(client)
        with client.websocket_connect(call["path"], headers={"Origin": ORIGIN}) as ws:
            for message in start_messages(call["call_sid"], call["token"]):
                ws.send_text(message)
            receive_until(ws, lambda m: m["event"] == "media")
            ws.send_text(stop_message())
        _refused(client, call["call_sid"], call["token"])  # used once already


def test_admission_guards() -> None:
    client = make_client(FakeLiveFactory(), web_call_rate_limit=2, web_call_access_code="open-sesame")
    with client:
        assert client.get("/api/web-calls/config").json()["access_code_required"] is True
        url, headers = "/api/web-calls", {"Origin": ORIGIN}
        assert client.post(url, json={}, headers={"Origin": "https://evil.example"}).status_code == 403
        assert client.post(url, json={"access_code": "nope"}, headers=headers).status_code == 403
        assert client.post(url, json={"access_code": "open-sesame"}, headers=headers).status_code == 201
        assert client.post(url, json={"access_code": "open-sesame"}, headers=headers).status_code == 201
        assert client.post(url, json={"access_code": "open-sesame"}, headers=headers).status_code == 429
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect("/ws/web-call", headers={"Origin": "https://evil.example"}) as ws,
        ):
            ws.receive_text()

    off = make_client(FakeLiveFactory(), enable_web_calls=False)
    with off:
        assert off.get("/api/web-calls/config").json()["enabled"] is False
        assert off.post("/api/web-calls", json={}, headers={"Origin": ORIGIN}).status_code == 404


def test_gemini_unavailable_tells_the_browser() -> None:
    from app.voice.gemini_live import GeminiLiveError

    client = make_client(FakeLiveFactory(connect_error=GeminiLiveError("rejected")))
    with client:
        call = admit(client)
        with client.websocket_connect(call["path"], headers={"Origin": ORIGIN}) as ws:
            for message in start_messages(call["call_sid"], call["token"]):
                ws.send_text(message)
            ended = json.loads(ws.receive_text())
    assert ended["event"] == "ended" and ended["reason"] == "gemini_unavailable"
    assert "technical problem" in ended["message"]
    assert _redis_hash(call["call_sid"])["status"] == "failed"  # not shown as a completed call
