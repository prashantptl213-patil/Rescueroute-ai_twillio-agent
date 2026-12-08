"""Twilio Media Streams simulator: a phone call without a phone.

Plays Twilio's part against a running backend and the real Gemini Live API:

1. POSTs a signed ``/voice/incoming`` and takes the stream token from the TwiML.
2. Opens ``/ws/media`` with a signed handshake, sends ``connected`` and ``start``.
3. Streams spoken WAV prompts as 8 kHz μ-law in real time (20 ms frames),
   with silence in between, exactly as a phone line would.
4. Records the agent's μ-law audio, ``clear`` events and timing, then sends
   ``stop`` and prints the transcript the backend stored in Redis.

Scenarios:
  conversation  greeting → "battery is dead" → "what did I say was wrong?" (Phase 3)
  interrupt     ask for a long explanation, then barge in mid-answer (Phase 4)

    backend/.venv/Scripts/python docs/build-log/phase_03_audio_bridge/stream_sim.py conversation
    backend/.venv/Scripts/python docs/build-log/phase_03_audio_bridge/stream_sim.py interrupt
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import secrets
import sys
import time
import wave
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import numpy as np

PHASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PHASE_DIR.parents[2] / "backend"))

from app.config import Settings  # noqa: E402
from app.voice.audio_codec import mulaw_to_pcm16, pcm16_to_mulaw  # noqa: E402
from app.voice.call_lifecycle import call_key, transcript_key  # noqa: E402
from redis.asyncio import Redis  # noqa: E402
from twilio.request_validator import RequestValidator  # noqa: E402
from websockets.asyncio.client import connect  # noqa: E402

AUDIO_DIR = PHASE_DIR / "test_audio"
OUT_DIR = PHASE_DIR / "output"
FRAME = 160  # 20 ms at 8 kHz
SILENCE = np.zeros(FRAME, dtype=np.int16)


def load_8k(name: str) -> np.ndarray:
    with wave.open(str(AUDIO_DIR / name), "rb") as wav:
        if wav.getframerate() != 8000 or wav.getsampwidth() != 2:
            raise ValueError(f"{name}: need 8 kHz 16-bit")
        return np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)


@dataclass
class Recorder:
    agent_audio: bytearray = field(default_factory=bytearray)  # μ-law as received
    media_times: list[float] = field(default_factory=list)
    clears: list[float] = field(default_factory=list)
    marks: list[str] = field(default_factory=list)

    def last_media_age(self) -> float:
        return time.monotonic() - self.media_times[-1] if self.media_times else 1e9


class Call:
    def __init__(self, settings: Settings, backend: str) -> None:
        self.settings = settings
        self.backend = backend.rstrip("/")
        self.call_sid = "CA" + secrets.token_hex(16)
        self.stream_sid = "MZ" + secrets.token_hex(16)
        self.rec = Recorder()
        self.ws = None
        self.started = time.monotonic()

    def _sign(self, url: str, params: dict[str, str]) -> str:
        return RequestValidator(self.settings.twilio_auth_token.get_secret_value()).compute_signature(url, params)

    async def answer(self) -> str:
        params = {
            "CallSid": self.call_sid,
            "AccountSid": self.settings.twilio_account_sid,
            "From": "+15550000000",
            "To": self.settings.twilio_phone_number or "",
            "CallStatus": "ringing",
            "Direction": "inbound",
        }
        sig = self._sign(self.settings.public_origin + "/voice/incoming", params)
        async with httpx.AsyncClient() as client:
            r = await client.post(self.backend + "/voice/incoming", data=params, headers={"X-Twilio-Signature": sig})
        r.raise_for_status()
        stream = ET.fromstring(r.text).find("Connect/Stream")  # noqa: S314
        if stream is None:
            raise RuntimeError(f"backend did not return a <Stream>: {r.text}")
        return stream.find("Parameter[@name='token']").get("value")  # type: ignore[union-attr]

    async def open(self, token: str) -> None:
        signed_url = self.settings.public_ws_origin + "/ws/media"
        ws_url = self.backend.replace("http://", "ws://").replace("https://", "wss://") + "/ws/media"
        self.ws = await connect(ws_url, additional_headers={"X-Twilio-Signature": self._sign(signed_url, {})})
        await self.ws.send(json.dumps({"event": "connected", "protocol": "Call", "version": "1.0.0"}))
        start = {
            "streamSid": self.stream_sid,
            "callSid": self.call_sid,
            "accountSid": self.settings.twilio_account_sid,
            "tracks": ["inbound"],
            "mediaFormat": {"encoding": "audio/x-mulaw", "sampleRate": 8000, "channels": 1},
            "customParameters": {"token": token},
        }
        await self.ws.send(
            json.dumps({"event": "start", "sequenceNumber": "1", "streamSid": self.stream_sid, "start": start})
        )
        self.started = time.monotonic()

    async def receive_forever(self) -> None:
        async for raw in self.ws:
            message = json.loads(raw)
            if message["event"] == "media":
                self.rec.agent_audio += base64.b64decode(message["media"]["payload"])
                self.rec.media_times.append(time.monotonic())
            elif message["event"] == "clear":
                self.rec.clears.append(time.monotonic())
            elif message["event"] == "mark":
                self.rec.marks.append(message["mark"]["name"])
                # Like Twilio: echo the mark back once "played" (we play instantly).
                await self.ws.send(json.dumps({"event": "mark", "streamSid": self.stream_sid, "mark": message["mark"]}))

    async def send_frames(self, samples: np.ndarray) -> float:
        """Stream samples in real time; returns when the last *voiced* frame was sent."""
        last_voiced = time.monotonic()
        for i in range(0, samples.size, FRAME):
            frame = samples[i : i + FRAME]
            if frame.size < FRAME:
                frame = np.pad(frame, (0, FRAME - frame.size))
            payload = base64.b64encode(pcm16_to_mulaw(frame)).decode()
            await self.ws.send(
                json.dumps(
                    {"event": "media", "streamSid": self.stream_sid, "media": {"track": "inbound", "payload": payload}}
                )
            )
            if np.sqrt(np.mean(frame.astype(np.float32) ** 2)) >= 500:
                last_voiced = time.monotonic()
            await asyncio.sleep(0.02)
        return last_voiced

    async def silence(self, seconds: float) -> None:
        await self.send_frames(np.zeros(int(8000 * seconds), dtype=np.int16))

    async def silence_until_agent_done(
        self, quiet: float = 1.5, limit_s: float = 30.0, speech_ended: float | None = None
    ) -> float | None:
        """Keep the line open with silence until the agent has spoken and gone quiet.

        Returns the time from the end of the caller's speech (``speech_ended``,
        default now) to the first agent audio.
        """
        began = speech_ended if speech_ended is not None else time.monotonic()
        first_audio = None
        while time.monotonic() - began < limit_s:
            await self.send_frames(SILENCE)
            if first_audio is None:
                after = [t for t in self.rec.media_times[-500:] if t > began]
                if after:
                    first_audio = after[0] - began
            # Agent audio arrives faster than real time; wait for playback length too.
            if first_audio is not None and self.rec.last_media_age() > quiet:
                break
        return first_audio

    async def stop(self) -> None:
        await self.ws.send(
            json.dumps(
                {
                    "event": "stop",
                    "sequenceNumber": "999",
                    "streamSid": self.stream_sid,
                    "stop": {"accountSid": self.settings.twilio_account_sid, "callSid": self.call_sid},
                }
            )
        )
        await asyncio.sleep(1.0)
        await self.ws.close()


async def report(call: Call, settings: Settings) -> list[dict]:
    redis = Redis.from_url(settings.redis_url.get_secret_value(), decode_responses=True)
    try:
        await asyncio.sleep(0.5)
        transcript = [json.loads(x) for x in await redis.lrange(transcript_key(call.call_sid), 0, -1)]
        state = await redis.hgetall(call_key(call.call_sid))
    finally:
        await redis.aclose()
    OUT_DIR.mkdir(exist_ok=True)
    out = OUT_DIR / f"{call.call_sid}.wav"
    with wave.open(str(out), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(mulaw_to_pcm16(bytes(call.rec.agent_audio)).tobytes())
    print("\nTranscript stored by the backend:")
    for entry in transcript:
        print(f"  {entry['role']:>6}: {entry['text']}")
    print(f"\nCall state: stage={state.get('stage')} end_reason={state.get('end_reason')}")
    metrics = {k[2:]: v for k, v in state.items() if k.startswith("m_")}
    print("Bridge metrics: " + ", ".join(f"{k}={v}" for k, v in sorted(metrics.items())))
    print(f"Agent audio received: {len(call.rec.agent_audio) / 8000:.1f} s, saved to {out}")
    return transcript


async def conversation(call: Call) -> dict[str, bool]:
    greet_latency = await call.silence_until_agent_done()
    print(
        f"greeting: first audio {greet_latency * 1000:.0f} ms after stream start" if greet_latency else "greeting: none"
    )
    results = {"greeting received": greet_latency is not None}
    for name in ("01_battery.wav", "02_context.wav"):
        speech_ended = await call.send_frames(load_8k(name))
        latency = await call.silence_until_agent_done(speech_ended=speech_ended)
        print(
            f"{name}: first agent audio {latency * 1000:.0f} ms after the caller's speech ended"
            if latency
            else f"{name}: no reply"
        )
        results[f"reply to {name}"] = latency is not None
    return results


async def interrupt(call: Call) -> dict[str, bool]:
    await call.silence_until_agent_done()
    await call.send_frames(load_8k("01_battery.wav"))
    await call.silence_until_agent_done()
    await call.send_frames(load_8k("03_long.wav"))
    # Let the long answer start, then barge in while it is still being played.
    await call.silence(0.3)
    began = time.monotonic()
    while not call.rec.media_times or call.rec.media_times[-1] < began:
        await call.silence(0.1)
    await call.silence(1.5)
    agent_audio_before = len(call.rec.agent_audio)
    clears_before = len(call.rec.clears)
    barge_at = time.monotonic()
    await call.send_frames(load_8k("04_barge_in.wav"))
    await call.silence_until_agent_done(quiet=2.0)
    clear_after = [t - barge_at for t in call.rec.clears[clears_before:]]
    print(
        f"agent audio before barge-in: {agent_audio_before / 8000:.1f} s; clear events after barge-in: "
        + (", ".join(f"{t * 1000:.0f} ms" for t in clear_after) or "none")
    )
    return {"clear sent after barge-in": bool(clear_after)}


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario", choices=["conversation", "interrupt"])
    parser.add_argument("--backend", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    settings = Settings()

    call = Call(settings, args.backend)
    token = await call.answer()
    await call.open(token)
    receiver = asyncio.create_task(call.receive_forever())
    try:
        results = await (conversation(call) if args.scenario == "conversation" else interrupt(call))
        await call.stop()
    finally:
        receiver.cancel()
    transcript = await report(call, settings)
    if args.scenario == "conversation":
        agent_text = " ".join(e["text"].lower() for e in transcript if e["role"] == "agent")
        caller_text = " ".join(e["text"].lower() for e in transcript if e["role"] == "caller")
        results["caller speech understood (battery)"] = "battery" in caller_text
        results["context kept (agent repeats battery)"] = agent_text.count("battery") >= 2
    else:
        caller_text = " ".join(e["text"].lower() for e in transcript if e["role"] == "caller")
        agent_last = next((e["text"].lower() for e in reversed(transcript) if e["role"] == "agent"), "")
        results["barge-in understood (flat tyre)"] = "flat" in caller_text
        results["agent responded to the change"] = any(w in agent_last for w in ("tyre", "tire", "flat"))
    print()
    for name, ok in results.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
