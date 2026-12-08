"""Phase 3: the /ws/media bridge end to end, with a fake Gemini and real Redis.

Each test plays Twilio's part: POST /voice/incoming (signed), read the stream
token from the TwiML, open /ws/media with a signed handshake, send
``connected`` and ``start``, stream μ-law media, and read what comes back.
"""

from __future__ import annotations

import base64
import json
import re
import xml.etree.ElementTree as ET

import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

from app.main import create_app
from app.voice.audio_codec import pcm16_to_mulaw
from app.voice.gemini_live import AudioOut, GeminiLiveError, Interrupted, OutputTranscript, TurnComplete
from tests.conftest import make_settings
from tests.fakes import FakeLiveFactory, agent_audio
from tests.integration.test_health import services_up
from tests.twilio_helpers import TEST_ACCOUNT_SID, TEST_AUTH_TOKEN, TEST_PUBLIC_URL, new_call_sid, sign, voice_params

pytestmark = [pytest.mark.integration, services_up]

WS_URL = TEST_PUBLIC_URL.replace("https://", "wss://") + "/ws/media"


class RecordingRedirector:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, settings, call_sid: str, twiml: str) -> bool:
        self.calls.append((call_sid, twiml))
        return True


def make_client(fake: FakeLiveFactory, **overrides):
    settings = make_settings(
        twilio_auth_token=TEST_AUTH_TOKEN,
        twilio_account_sid=TEST_ACCOUNT_SID,
        public_base_url=TEST_PUBLIC_URL,
        google_api_key="AIza" + "k" * 35,
        **overrides,
    )
    redirector = RecordingRedirector()
    app = create_app(settings, live_factory=fake, call_redirector=redirector)
    return TestClient(app), settings, redirector


def answer_call(client: TestClient, settings, call_sid: str) -> str:
    """POST /voice/incoming and return the stream token from the TwiML."""
    params = voice_params(call_sid)
    headers = {"X-Twilio-Signature": sign(settings, "/voice/incoming", params)}
    r = client.post("/voice/incoming", data=params, headers=headers)
    assert r.status_code == 200, r.text
    root = ET.fromstring(r.text)  # noqa: S314
    stream = root.find("Connect/Stream")
    assert stream is not None, r.text
    assert stream.get("url") == WS_URL
    return stream.find("Parameter[@name='token']").get("value")  # type: ignore[union-attr]


def ws_headers(url: str = WS_URL, token: str = TEST_AUTH_TOKEN) -> dict[str, str]:
    return {"X-Twilio-Signature": RequestValidator(token).compute_signature(url, {})}


def start_messages(call_sid: str, token: str, stream_sid: str = "MZ" + "0" * 32) -> list[str]:
    return [
        json.dumps({"event": "connected", "protocol": "Call", "version": "1.0.0"}),
        json.dumps(
            {
                "event": "start",
                "sequenceNumber": "1",
                "streamSid": stream_sid,
                "start": {
                    "streamSid": stream_sid,
                    "callSid": call_sid,
                    "accountSid": TEST_ACCOUNT_SID,
                    "tracks": ["inbound"],
                    "mediaFormat": {"encoding": "audio/x-mulaw", "sampleRate": 8000, "channels": 1},
                    "customParameters": {"token": token},
                },
            }
        ),
    ]


def media_message(samples: np.ndarray, stream_sid: str = "MZ" + "0" * 32) -> str:
    payload = base64.b64encode(pcm16_to_mulaw(samples)).decode()
    return json.dumps({"event": "media", "streamSid": stream_sid, "media": {"track": "inbound", "payload": payload}})


def speech_frame() -> np.ndarray:
    t = np.arange(160) / 8000
    return (8000 * np.sin(2 * np.pi * 300 * t)).astype(np.int16)


def receive_until(ws, predicate, limit: int = 500) -> list[dict]:
    messages = []
    for _ in range(limit):
        message = json.loads(ws.receive_text())
        messages.append(message)
        if predicate(message):
            return messages
    raise AssertionError(f"condition not met in {limit} messages")


def receive_n(ws, count: int) -> list[dict]:
    return [json.loads(ws.receive_text()) for _ in range(count)]


def receive_media(ws, count: int) -> list[dict]:
    """The next ``count`` media messages, skipping playback marks."""
    media: list[dict] = []
    while len(media) < count:
        message = json.loads(ws.receive_text())
        if message["event"] != "mark":
            media.append(message)
    return media


def stop_message() -> str:
    return json.dumps({"event": "stop", "sequenceNumber": "99", "stop": {"accountSid": TEST_ACCOUNT_SID}})


# --------------------------------------------------------------------------- happy path


def test_full_call_greeting_conversation_and_hangup() -> None:
    fake = FakeLiveFactory(greeting_seconds=0.2, reply_seconds=0.3)
    client, settings, redirector = make_client(fake)
    call_sid = new_call_sid()
    with client:
        token = answer_call(client, settings, call_sid)
        with client.websocket_connect("/ws/media", headers=ws_headers()) as ws:
            for message in start_messages(call_sid, token):
                ws.send_text(message)

            # Greeting: 0.2 s of agent audio = 10 Twilio frames of 160 μ-law bytes.
            greeting = receive_media(ws, 10)
            assert all(m["event"] == "media" and m["streamSid"] == "MZ" + "0" * 32 for m in greeting)
            assert all(len(base64.b64decode(m["media"]["payload"])) == 160 for m in greeting)

            # Caller speaks 300 ms; the fake replies after 200 ms with 0.3 s (15 frames).
            for _ in range(15):
                ws.send_text(media_message(speech_frame()))
            reply = receive_media(ws, 15)
            assert all(m["event"] == "media" for m in reply)
            ws.send_text(stop_message())

        session = fake.sessions[0]
        assert session.texts and "Greet them" in session.texts[0]
        # 300 ms of 8 kHz caller audio arrives as ~300 ms of 16 kHz PCM16.
        assert 9000 <= len(session.audio_received) <= 9600
        assert session.closed
        assert redirector.calls == []  # caller hung up: nothing to say

        from tests.integration.test_voice_webhook import _redis_hash, _transcript

        data = _redis_hash(call_sid)
        assert data["stage"] == "ended"
        assert data["end_reason"] == "caller_hangup"
        roles = [entry["role"] for entry in _transcript(call_sid)]
        assert "agent" in roles and "caller" in roles


def test_system_instruction_and_audio_config_sent_to_gemini() -> None:
    fake = FakeLiveFactory()
    client, settings, _ = make_client(fake)
    call_sid = new_call_sid()
    with client:
        token = answer_call(client, settings, call_sid)
        with client.websocket_connect("/ws/media", headers=ws_headers()) as ws:
            for message in start_messages(call_sid, token):
                ws.send_text(message)
            receive_until(ws, lambda m: m["event"] == "media")
            ws.send_text(stop_message())
    config = fake.sessions[0].config
    assert "RescueRoute" in str(config.system_instruction)
    assert config.response_modalities == ["AUDIO"]


# --------------------------------------------------------------------------- admission


def test_unsigned_handshake_rejected() -> None:
    fake = FakeLiveFactory()
    client, _, _ = make_client(fake)
    with client, pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws/media") as ws:
        ws.receive_text()
    assert fake.sessions == []


@pytest.mark.parametrize(
    "signed_url",
    [WS_URL, WS_URL + "/", TEST_PUBLIC_URL + "/ws/media", TEST_PUBLIC_URL + "/ws/media/"],
)
def test_all_documented_signature_url_forms_accepted(signed_url: str) -> None:
    fake = FakeLiveFactory()
    client, settings, _ = make_client(fake)
    call_sid = new_call_sid()
    with client:
        token = answer_call(client, settings, call_sid)
        with client.websocket_connect("/ws/media", headers=ws_headers(signed_url)) as ws:
            for message in start_messages(call_sid, token):
                ws.send_text(message)
            receive_until(ws, lambda m: m["event"] == "media")
            ws.send_text(stop_message())
    assert fake.sessions and fake.sessions[0].entered


def test_wrong_token_rejected_and_caller_hears_apology() -> None:
    fake = FakeLiveFactory()
    client, settings, redirector = make_client(fake)
    call_sid = new_call_sid()
    with client:
        answer_call(client, settings, call_sid)
        with client.websocket_connect("/ws/media", headers=ws_headers()) as ws:
            for message in start_messages(call_sid, "forged-token"):
                ws.send_text(message)
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()
    assert closed.value.code == 1008
    assert fake.sessions == []
    assert redirector.calls and "technical problem" in redirector.calls[0][1]


def test_token_is_single_use() -> None:
    fake = FakeLiveFactory()
    client, settings, _ = make_client(fake)
    call_sid = new_call_sid()
    with client:
        token = answer_call(client, settings, call_sid)
        with client.websocket_connect("/ws/media", headers=ws_headers()) as ws:
            for message in start_messages(call_sid, token):
                ws.send_text(message)
            receive_until(ws, lambda m: m["event"] == "media")
            ws.send_text(stop_message())
        with client.websocket_connect("/ws/media", headers=ws_headers()) as ws:
            for message in start_messages(call_sid, token):
                ws.send_text(message)
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
    assert len(fake.sessions) == 1


def test_concurrent_call_limit() -> None:
    fake = FakeLiveFactory()
    client, settings, _ = make_client(fake, max_concurrent_calls=1)
    first, second = new_call_sid(), new_call_sid()
    with client:
        token = answer_call(client, settings, first)
        with client.websocket_connect("/ws/media", headers=ws_headers()) as ws:
            for message in start_messages(first, token):
                ws.send_text(message)
            receive_until(ws, lambda m: m["event"] == "media")
            params = voice_params(second)
            r = client.post(
                "/voice/incoming",
                data=params,
                headers={"X-Twilio-Signature": sign(settings, "/voice/incoming", params)},
            )
            assert "lines are busy" in r.text
            ws.send_text(stop_message())


def test_two_simultaneous_calls_are_isolated() -> None:
    """Phase 12: two live calls at once each get their own Gemini session, audio and transcript."""
    from tests.integration.test_voice_webhook import _transcript

    fake = FakeLiveFactory()
    client, settings, _ = make_client(fake, max_concurrent_calls=2)
    first, second = new_call_sid(), new_call_sid()
    with client:
        token_a = answer_call(client, settings, first)
        token_b = answer_call(client, settings, second)
        with (
            client.websocket_connect("/ws/media", headers=ws_headers()) as ws_a,
            client.websocket_connect("/ws/media", headers=ws_headers()) as ws_b,
        ):
            for message in start_messages(first, token_a, stream_sid="MZ" + "a" * 32):
                ws_a.send_text(message)
            for message in start_messages(second, token_b, stream_sid="MZ" + "b" * 32):
                ws_b.send_text(message)
            greeting_a = receive_until(ws_a, lambda m: m["event"] == "media")
            greeting_b = receive_until(ws_b, lambda m: m["event"] == "media")
            assert greeting_a[-1]["streamSid"] == "MZ" + "a" * 32
            assert greeting_b[-1]["streamSid"] == "MZ" + "b" * 32
            assert len(fake.sessions) == 2 and fake.sessions[0] is not fake.sessions[1]
            ws_a.send_text(stop_message())
            ws_b.send_text(stop_message())
        for call_sid in (first, second):
            entries = _transcript(call_sid)
            assert entries and all(entry["role"] in ("agent", "caller") for entry in entries)
    assert all(session.closed for session in fake.sessions)


# --------------------------------------------------------------------------- failures


def test_gemini_unavailable_caller_hears_apology() -> None:
    fake = FakeLiveFactory(connect_error=GeminiLiveError("403 PERMISSION_DENIED"))
    client, settings, redirector = make_client(fake)
    call_sid = new_call_sid()
    with client:
        token = answer_call(client, settings, call_sid)
        with client.websocket_connect("/ws/media", headers=ws_headers()) as ws:
            for message in start_messages(call_sid, token):
                ws.send_text(message)
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
    assert redirector.calls and "technical problem" in redirector.calls[0][1]


def test_gemini_closing_mid_call_tells_caller() -> None:
    fake = FakeLiveFactory(close_after_greeting=True)
    client, settings, redirector = make_client(fake)
    call_sid = new_call_sid()
    with client:
        token = answer_call(client, settings, call_sid)
        with client.websocket_connect("/ws/media", headers=ws_headers()) as ws:
            for message in start_messages(call_sid, token):
                ws.send_text(message)
            with pytest.raises(WebSocketDisconnect):
                for _ in range(100):
                    ws.receive_text()
    assert redirector.calls and "lost the connection" in redirector.calls[0][1]


def test_malformed_messages_are_ignored_then_stream_closed() -> None:
    fake = FakeLiveFactory(respond_after_bytes=10**9)
    client, settings, redirector = make_client(fake)
    call_sid = new_call_sid()
    with client:
        token = answer_call(client, settings, call_sid)
        with client.websocket_connect("/ws/media", headers=ws_headers()) as ws:
            for message in start_messages(call_sid, token):
                ws.send_text(message)
            receive_media(ws, 10)  # greeting
            assert json.loads(ws.receive_text())["event"] == "mark"  # end of the greeting
            ws.send_text("not json")
            ws.send_text(json.dumps({"event": "media", "media": {"payload": "%%%"}}))
            ws.send_text(media_message(speech_frame()))  # still accepted afterwards
            for _ in range(60):
                ws.send_text("garbage")
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
    assert len(fake.sessions[0].audio_received) > 0
    assert redirector.calls and "lost the connection" in redirector.calls[0][1]


# --------------------------------------------------------------------------- interruption (basic)


def test_interruption_sends_clear_and_drops_stale_audio() -> None:
    import time

    import redis

    from app.voice.call_lifecycle import call_key
    from tests.conftest import TEST_REDIS_URL

    script = [
        AudioOut(agent_audio(0.1)),
        Interrupted(),
        AudioOut(agent_audio(0.04, freq=880)),
        OutputTranscript("new answer"),
        TurnComplete(),
    ]
    fake = FakeLiveFactory(script=script)
    client, settings, _ = make_client(fake)
    call_sid = new_call_sid()
    store = redis.Redis.from_url(TEST_REDIS_URL, decode_responses=True)
    with client:
        token = answer_call(client, settings, call_sid)
        with client.websocket_connect("/ws/media", headers=ws_headers()) as ws:
            for message in start_messages(call_sid, token):
                ws.send_text(message)
            messages = receive_until(ws, lambda m: m["event"] == "clear", limit=20)
            after = receive_n(ws, 2)
            ws.send_text(stop_message())
            # Leaving this block cancels the server side in the test client, so wait for the final record here.
            deadline = time.monotonic() + 5
            while store.hget(call_key(call_sid), "stage") != "ended" and time.monotonic() < deadline:
                time.sleep(0.05)
        stored = store.hgetall(call_key(call_sid))
    assert messages[-1] == {"event": "clear", "streamSid": "MZ" + "0" * 32}
    assert all(m["event"] == "media" for m in after)
    # Phase 11: the latency of handling the interruption and of opening Gemini is recorded with the call.
    assert float(stored["m_interruption_clear_median_ms"]) >= 0
    assert float(stored["m_gemini_connect_ms"]) >= 0 and stored["m_interruptions"] == "1"


def test_token_appears_only_in_twiml_parameter() -> None:
    fake = FakeLiveFactory()
    client, settings, _ = make_client(fake)
    call_sid = new_call_sid()
    with client:
        params = voice_params(call_sid)
        r = client.post(
            "/voice/incoming", data=params, headers={"X-Twilio-Signature": sign(settings, "/voice/incoming", params)}
        )
    assert re.search(r'<Stream url="wss://[^"?]+/ws/media">', r.text)  # no query string in the URL
