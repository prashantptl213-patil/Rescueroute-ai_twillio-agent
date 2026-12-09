"""Phase 4: barge-in during playback, silence handling, wrap-up and Gemini session resumption.

Same setup as ``test_media_stream.py`` (fake Gemini, real Redis), but here the
test also plays Twilio's playback role: it echoes marks back only when it
decides the audio has "played".
"""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.main import create_app
from app.voice.call_bridge import SILENCE_GOODBYE, WRAP_UP_NOTICE
from app.voice.gemini_live import (
    AudioOut,
    GoAway,
    Interrupted,
    OutputTranscript,
    ResumptionHandle,
    SpeechEnded,
    SpeechStarted,
    TurnComplete,
)
from tests.conftest import make_settings
from tests.fakes import FakeLiveFactory, agent_audio
from tests.integration.test_health import services_up
from tests.integration.test_media_stream import (
    RecordingRedirector,
    answer_call,
    media_message,
    receive_media,
    receive_until,
    speech_frame,
    start_messages,
    stop_message,
    ws_headers,
)
from tests.integration.test_voice_webhook import _redis_hash, _transcript
from tests.twilio_helpers import TEST_ACCOUNT_SID, TEST_AUTH_TOKEN, TEST_PUBLIC_URL, new_call_sid

pytestmark = [pytest.mark.integration, services_up]

STREAM_SID = "MZ" + "0" * 32


def make_client(fake: FakeLiveFactory, **fast: object):
    """Like test_media_stream.make_client, but ``fast`` values skip validation (sub-second timers)."""
    settings = make_settings(
        twilio_auth_token=TEST_AUTH_TOKEN,
        twilio_account_sid=TEST_ACCOUNT_SID,
        public_base_url=TEST_PUBLIC_URL,
        google_api_key="AIza" + "k" * 35,
    ).model_copy(update=fast)
    redirector = RecordingRedirector()
    return TestClient(create_app(settings, live_factory=fake, call_redirector=redirector)), settings, redirector


def mark_echo(name: str) -> str:
    return json.dumps({"event": "mark", "sequenceNumber": "5", "streamSid": STREAM_SID, "mark": {"name": name}})


def play_until_closed(ws, limit: int = 2000) -> list[dict]:
    """Behave like Twilio with instant playback: echo every mark until the server closes."""
    received: list[dict] = []
    for _ in range(limit):
        try:
            message = json.loads(ws.receive_text())
        except WebSocketDisconnect:
            return received
        received.append(message)
        if message["event"] == "mark":
            ws.send_text(mark_echo(message["mark"]["name"]))
    raise AssertionError("server never closed the stream")


def metric(call_sid: str, name: str) -> int:
    return int(_redis_hash(call_sid)[f"m_{name}"])


def connect(client: TestClient, settings, call_sid: str):
    token = answer_call(client, settings, call_sid)
    ws = client.websocket_connect("/ws/media", headers=ws_headers())
    return ws, start_messages(call_sid, token)


# --------------------------------------------------------------------------- barge-in


def test_barge_in_after_generation_ended_clears_buffered_audio() -> None:
    """The gap from Phase 3: Gemini has finished, Twilio is still playing, the caller talks."""
    script = [AudioOut(agent_audio(1.2)), OutputTranscript("a long answer"), TurnComplete()]
    fake = FakeLiveFactory(script=script, on_caller_audio=[SpeechStarted()])
    client, settings, _ = make_client(fake)
    call_sid = new_call_sid()
    with client:
        ws_cm, start = connect(client, settings, call_sid)
        with ws_cm as ws:
            for message in start:
                ws.send_text(message)
            # Read the whole turn but echo no marks: the caller is still hearing it.
            turn = receive_until(ws, lambda m: m["event"] == "mark" and m["mark"]["name"] == "g0.2")
            assert sum(m["event"] == "media" for m in turn) >= 55
            ws.send_text(media_message(speech_frame()))  # → Gemini VAD: SpeechStarted
            receive_until(ws, lambda m: m["event"] == "clear", limit=5)
            ws.send_text(stop_message())
    assert metric(call_sid, "barge_ins_during_playback") == 1
    assert metric(call_sid, "interruptions") == 1


def test_speech_after_playback_finished_is_not_a_barge_in() -> None:
    script = [AudioOut(agent_audio(0.2)), TurnComplete()]
    fake = FakeLiveFactory(script=script, on_caller_audio=[SpeechStarted(), SpeechEnded()])
    client, settings, _ = make_client(fake)
    call_sid = new_call_sid()
    with client:
        ws_cm, start = connect(client, settings, call_sid)
        with ws_cm as ws:
            for message in start:
                ws.send_text(message)
            mark = receive_until(ws, lambda m: m["event"] == "mark")[-1]
            ws.send_text(mark_echo(mark["mark"]["name"]))  # played to the end
            ws.send_text(media_message(speech_frame()))
            ws.send_text(stop_message())
            with pytest.raises(WebSocketDisconnect):
                while True:
                    assert json.loads(ws.receive_text())["event"] != "clear"
    assert metric(call_sid, "interruptions") == 0


def test_barge_in_while_generating_mutes_rest_of_turn_and_clears_once() -> None:
    script = [AudioOut(agent_audio(0.3))]
    on_speech = [
        SpeechStarted(),
        AudioOut(agent_audio(0.5, freq=880)),  # generated before Gemini noticed: must not play
        Interrupted(),
        AudioOut(agent_audio(0.1, freq=440)),
        TurnComplete(),
    ]
    fake = FakeLiveFactory(script=script, on_caller_audio=on_speech)
    client, settings, _ = make_client(fake)
    call_sid = new_call_sid()
    with client:
        ws_cm, start = connect(client, settings, call_sid)
        with ws_cm as ws:
            for message in start:
                ws.send_text(message)
            receive_media(ws, 10)
            ws.send_text(media_message(speech_frame()))
            receive_until(ws, lambda m: m["event"] == "clear")
            after = receive_until(ws, lambda m: m["event"] == "mark")
            ws.send_text(stop_message())
    media_after = [m for m in after if m["event"] == "media"]
    # Only the 0.1 s answer after Interrupted (5 frames), none of the 0.5 s muted audio (25 frames).
    assert 4 <= len(media_after) <= 6
    assert all(m["event"] in ("media", "mark") for m in after)
    assert metric(call_sid, "interruptions") == 1


# --------------------------------------------------------------------------- silence and time limit


def test_silence_check_in_then_goodbye_then_hang_up() -> None:
    fake = FakeLiveFactory(greeting_seconds=0.2)
    client, settings, redirector = make_client(
        fake, inactivity_prompt_seconds=0.5, inactivity_max_prompts=1, max_call_duration_seconds=20
    )
    call_sid = new_call_sid()
    with client:
        ws_cm, start = connect(client, settings, call_sid)
        with ws_cm as ws:
            for message in start:
                ws.send_text(message)
            play_until_closed(ws)
    texts = fake.sessions[0].texts
    assert len(texts) == 3, texts  # opening prompt, one check-in, goodbye
    assert "said nothing for" in texts[1]
    assert texts[2] == SILENCE_GOODBYE
    assert _redis_hash(call_sid)["end_reason"] == "inactivity"
    assert metric(call_sid, "silence_prompts") == 1
    assert redirector.calls == []  # the stream closes and the TwiML's <Hangup/> ends the call


def test_goodbye_waits_until_the_caller_has_heard_it() -> None:
    fake = FakeLiveFactory(greeting_seconds=0.2)
    client, settings, _ = make_client(
        fake, inactivity_prompt_seconds=0.3, inactivity_max_prompts=1, max_call_duration_seconds=20
    )
    call_sid = new_call_sid()
    with client:
        ws_cm, start = connect(client, settings, call_sid)
        with ws_cm as ws:
            for message in start:
                ws.send_text(message)
            echoed = 0
            while echoed < 2:  # greeting and check-in played; then hold back the goodbye's mark
                message = json.loads(ws.receive_text())
                if message["event"] == "mark":
                    ws.send_text(mark_echo(message["mark"]["name"]))
                    echoed += 1
            goodbye_mark = receive_until(ws, lambda m: m["event"] == "mark")[-1]["mark"]["name"]
            assert _redis_hash(call_sid)["stage"] == "conversation"  # still waiting for playback
            ws.send_text(mark_echo(goodbye_mark))
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
    assert _redis_hash(call_sid)["end_reason"] == "inactivity"


def test_caller_speaking_cancels_a_silence_goodbye() -> None:
    fake = FakeLiveFactory(greeting_seconds=0.2, respond_after_bytes=10**9, on_caller_audio=[SpeechStarted()])
    client, settings, _ = make_client(
        fake, inactivity_prompt_seconds=0.3, inactivity_max_prompts=1, max_call_duration_seconds=20
    )
    call_sid = new_call_sid()
    with client:
        ws_cm, start = connect(client, settings, call_sid)
        with ws_cm as ws:
            for message in start:
                ws.send_text(message)
            echoed = 0
            while echoed < 2:  # greeting and check-in played
                message = json.loads(ws.receive_text())
                if message["event"] == "mark":
                    ws.send_text(mark_echo(message["mark"]["name"]))
                    echoed += 1
            receive_until(ws, lambda m: m["event"] == "mark")  # goodbye generated, still playing
            ws.send_text(media_message(speech_frame()))  # "Sorry, I'm here!"
            receive_until(ws, lambda m: m["event"] == "clear", limit=5)
            # Had the goodbye still counted, the bridge would hang up within one watchdog tick.
            time.sleep(1.0)
            ws.send_text(stop_message())
    assert _redis_hash(call_sid)["end_reason"] == "caller_hangup"


def test_wrap_up_notice_before_time_limit() -> None:
    fake = FakeLiveFactory(greeting_seconds=0.2)
    client, settings, redirector = make_client(fake, max_call_duration_seconds=2, call_wrap_up_seconds=1.5)
    call_sid = new_call_sid()
    with client:
        ws_cm, start = connect(client, settings, call_sid)
        with ws_cm as ws:
            for message in start:
                ws.send_text(message)
            play_until_closed(ws)
    texts = fake.sessions[0].texts
    assert any(t == WRAP_UP_NOTICE.format(seconds=round(1.5)) or "time limit" in t for t in texts[1:]), texts
    assert _redis_hash(call_sid)["end_reason"] == "max_duration"
    assert redirector.calls and "time limit" in redirector.calls[0][1].lower()


# --------------------------------------------------------------------------- session resumption


@pytest.mark.parametrize(
    "first_session_ends",
    [{"close_first_after_greeting": True}, {"go_away_after_greeting": 10.0}],
    ids=["connection_dropped", "go_away"],
)
def test_gemini_session_resumes_and_call_continues(first_session_ends: dict) -> None:
    fake = FakeLiveFactory(greeting_seconds=0.2, reply_seconds=0.2, handle="resume-h1", **first_session_ends)
    client, settings, redirector = make_client(fake)
    call_sid = new_call_sid()
    with client:
        ws_cm, start = connect(client, settings, call_sid)
        with ws_cm as ws:
            for message in start:
                ws.send_text(message)
            receive_media(ws, 10)  # greeting from the first session
            for _ in range(15):
                ws.send_text(media_message(speech_frame()))
            reply = receive_media(ws, 10)  # answered by the resumed session
            assert all(m["event"] == "media" for m in reply)
            ws.send_text(stop_message())
    assert len(fake.sessions) == 2
    first, second = fake.sessions
    assert first.closed and first.config.session_resumption.handle is None
    assert second.config.session_resumption.handle == "resume-h1"
    assert second.texts == []  # no second greeting
    assert len(second.audio_received) > 0
    assert redirector.calls == []
    assert metric(call_sid, "resumptions") == 1
    assert _redis_hash(call_sid)["end_reason"] == "caller_hangup"


def test_without_a_handle_a_dropped_session_ends_the_call() -> None:
    fake = FakeLiveFactory(close_first_after_greeting=True)
    client, settings, redirector = make_client(fake)
    call_sid = new_call_sid()
    with client:
        ws_cm, start = connect(client, settings, call_sid)
        with ws_cm as ws:
            for message in start:
                ws.send_text(message)
            play_until_closed(ws)
    assert len(fake.sessions) == 1
    assert redirector.calls and "lost the connection" in redirector.calls[0][1]


def test_go_away_mid_turn_waits_for_the_turn_and_keeps_its_transcript() -> None:
    script = [
        AudioOut(agent_audio(0.2)),
        ResumptionHandle("resume-h2"),
        GoAway(30.0),
        AudioOut(agent_audio(0.4)),
        OutputTranscript("the whole answer"),
        TurnComplete(),
    ]
    fake = FakeLiveFactory(script=script)
    client, settings, redirector = make_client(fake)
    call_sid = new_call_sid()
    with client:
        ws_cm, start = connect(client, settings, call_sid)
        with ws_cm as ws:
            for message in start:
                ws.send_text(message)
            receive_media(ws, 30)  # all 0.6 s of the turn reaches the caller
            deadline = time.monotonic() + 3
            while len(fake.sessions) < 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            ws.send_text(stop_message())
    assert len(fake.sessions) == 2
    assert fake.sessions[1].config.session_resumption.handle == "resume-h2"
    assert {"role": "agent", "text": "the whole answer"}.items() <= _transcript(call_sid)[0].items()
    assert redirector.calls == []


def test_go_away_deadline_forces_reconnect_even_if_the_turn_never_ends() -> None:
    script = [AudioOut(agent_audio(0.2)), ResumptionHandle("resume-h3"), GoAway(2.5)]  # no TurnComplete
    fake = FakeLiveFactory(script=script)
    client, settings, _ = make_client(fake)
    call_sid = new_call_sid()
    with client:
        ws_cm, start = connect(client, settings, call_sid)
        with ws_cm as ws:
            for message in start:
                ws.send_text(message)
            receive_media(ws, 10)
            deadline = time.monotonic() + 3  # the timer fires 2.5 - 2.0 = 0.5 s after GoAway
            while len(fake.sessions) < 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            ws.send_text(stop_message())
    assert len(fake.sessions) == 2
    assert metric(call_sid, "resumptions") == 1
