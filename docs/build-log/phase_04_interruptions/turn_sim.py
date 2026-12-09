"""Phase 4 simulator: the Phase 3 Twilio simulator with a realistic playback clock.

Real Twilio plays agent audio at 1x speed from a buffer, and echoes a mark only
when the audio before it has been played. Gemini generates audio faster than
real time, so there is a window where Gemini has *finished* but the caller is
still *hearing* the answer. This simulator reproduces that window:

* every received 20 ms media frame extends the "playing until" time by 20 ms;
* a mark is echoed when playback reaches it;
* ``clear`` empties the buffer and immediately echoes every pending mark,
  as Twilio does;
* ``--jitter-buffer S`` delays the start of playback by S seconds, like the
  extra buffering of a real phone path (Twilio edge, carrier jitter buffer).

Measured with gemini-4-live (2026-12-08): Gemini streams about 1.2 s ahead of
real time but sends ``turn_complete`` only when that audio *would* have
finished playing. With no extra buffering there is therefore no window where
Gemini has finished but the caller still hears the answer. The window opens
by exactly the phone path's extra buffering, which ``--jitter-buffer`` models.

Scenarios (real backend, real Gemini Live, no phone):
  playback_barge_in  barge in after Gemini finished generating but while the answer still plays
  interrupt          barge in while Gemini is still generating
  silence            say nothing after the greeting: expect check-ins, a goodbye, and a hang-up

    backend/.venv/Scripts/python docs/build-log/phase_04_interruptions/turn_sim.py playback_barge_in
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import time
from pathlib import Path

import numpy as np

PHASE3 = Path(__file__).resolve().parent.parent / "phase_03_audio_bridge"
sys.path.insert(0, str(PHASE3))

import stream_sim as base  # noqa: E402
from redis.asyncio import Redis  # noqa: E402
from websockets.exceptions import ConnectionClosed  # noqa: E402

from app.config import Settings  # noqa: E402
from app.voice.call_lifecycle import call_key  # noqa: E402

base.AUDIO_DIR = PHASE3 / "test_audio"
base.OUT_DIR = Path(__file__).resolve().parent / "output"
FRAME_S = 0.02


class PlaybackCall(base.Call):
    def __init__(self, settings: Settings, backend: str, jitter_buffer: float = 0.0) -> None:
        super().__init__(settings, backend)
        self.jitter_buffer = jitter_buffer
        self.play_until = 0.0
        self.pending_marks: list[tuple[str, float]] = []  # (name, plays at)
        self.cut_seconds: list[float] = []  # buffered audio discarded by each clear
        self.server_closed = asyncio.Event()
        self.mark_lead: list[float] = []  # seconds still to play when each mark arrived
        # The bridge marks every 50 frames and once at the end of a turn; a mark after
        # fewer frames is the closing one, i.e. Gemini has finished generating.
        self.turn_end_marks: list[float] = []
        self._frames_since_mark = 0

    # ------------------------------------------------------------------ Twilio's side

    def buffered_seconds(self) -> float:
        return max(0.0, self.play_until - time.monotonic())

    async def _echo(self, name: str) -> None:
        message = {
            "event": "mark",
            "sequenceNumber": "0",
            "streamSid": self.stream_sid,
            "mark": {"name": name},
        }
        try:
            await self.ws.send(json.dumps(message))
        except ConnectionClosed:
            pass

    async def _echo_due_marks(self) -> None:
        while True:
            await asyncio.sleep(FRAME_S)
            now = time.monotonic()
            due = [m for m in self.pending_marks if m[1] <= now]
            self.pending_marks = [m for m in self.pending_marks if m[1] > now]
            for name, _ in due:
                await self._echo(name)

    async def receive_forever(self) -> None:
        echoer = asyncio.create_task(self._echo_due_marks())
        try:
            async for raw in self.ws:
                message = json.loads(raw)
                now = time.monotonic()
                if message["event"] == "media":
                    self.rec.agent_audio += base64.b64decode(message["media"]["payload"])
                    self.rec.media_times.append(now)
                    self.play_until = max(now + self.jitter_buffer, self.play_until) + FRAME_S
                    self._frames_since_mark += 1
                elif message["event"] == "mark":
                    self.rec.marks.append(message["mark"]["name"])
                    self.mark_lead.append(self.buffered_seconds())
                    if 0 < self._frames_since_mark < 50:
                        self.turn_end_marks.append(now)
                    self._frames_since_mark = 0
                    self.pending_marks.append((message["mark"]["name"], max(now, self.play_until)))
                elif message["event"] == "clear":
                    self.rec.clears.append(now)
                    self.cut_seconds.append(self.buffered_seconds())
                    self.play_until = now
                    cleared, self.pending_marks = self.pending_marks, []
                    for name, _ in cleared:
                        await self._echo(name)
        except ConnectionClosed:
            pass
        finally:
            echoer.cancel()
            self.server_closed.set()

    # ------------------------------------------------------------------ the caller's side

    async def send_frames(self, samples: np.ndarray) -> float:
        if self.server_closed.is_set():
            return time.monotonic()
        try:
            return await super().send_frames(samples)
        except ConnectionClosed:
            return time.monotonic()

    async def silence_until_agent_done(
        self,
        quiet: float = 1.0,
        limit_s: float = 30.0,
        speech_ended: float | None = None,
    ) -> float | None:
        """Send silence until the agent has spoken and the caller has *heard* all of it."""
        began = speech_ended if speech_ended is not None else time.monotonic()
        first_audio = None
        while time.monotonic() - began < limit_s and not self.server_closed.is_set():
            await self.send_frames(base.SILENCE)
            if first_audio is None:
                after = [t for t in self.rec.media_times[-500:] if t > began]
                if after:
                    first_audio = after[0] - began
            if first_audio is not None and time.monotonic() - self.play_until > quiet:
                break
        return first_audio

    async def stop(self) -> None:
        if not self.server_closed.is_set():
            await super().stop()


async def call_state(settings: Settings, call_sid: str) -> dict[str, str]:
    redis = Redis.from_url(settings.redis_url.get_secret_value(), decode_responses=True)
    try:
        await asyncio.sleep(0.5)
        return await redis.hgetall(call_key(call_sid))
    finally:
        await redis.aclose()


# --------------------------------------------------------------------------- scenarios


async def playback_barge_in(call: PlaybackCall) -> dict[str, bool]:
    await call.silence_until_agent_done()
    speech_ended = await call.send_frames(base.load_8k("03_long.wav"))
    marks_before, ends_before = len(call.mark_lead), len(call.turn_end_marks)
    # Barge in the moment Gemini finishes generating: the answer is still playing.
    while time.monotonic() - speech_ended < 60 and len(call.turn_end_marks) == ends_before:
        await call.send_frames(base.SILENCE)
    lead = call.mark_lead[marks_before:]
    buffered = call.buffered_seconds()
    print("Seconds of answer still to play when each mark arrived: " + ", ".join(f"{x:.1f}" for x in lead))
    print(f"Gemini finished generating; {buffered:.1f} s of the answer still queued for playback at barge-in")
    clears_before = len(call.rec.clears)
    barge_at = time.monotonic()
    await call.send_frames(base.load_8k("04_barge_in.wav"))
    await call.silence_until_agent_done(quiet=1.5)
    clear_after = [t - barge_at for t in call.rec.clears[clears_before:]]
    cut = call.cut_seconds[clears_before:]
    print(
        "clear after barge-in: "
        + (
            ", ".join(
                f"{t * 1000:.0f} ms (discarded {c:.1f} s of audio)" for t, c in zip(clear_after, cut, strict=True)
            )
            or "none"
        )
    )
    return {
        "answer still playing when the caller barged in (precondition)": buffered >= 1.0,
        "clear sent within 1.5 s of the barge-in starting": bool(clear_after) and clear_after[0] <= 1.5,
    }


async def interrupt(call: PlaybackCall) -> dict[str, bool]:
    await call.silence_until_agent_done()
    await call.send_frames(base.load_8k("03_long.wav"))
    began = time.monotonic()
    while not call.rec.media_times or call.rec.media_times[-1] < began:
        await call.silence(0.1)
    await call.silence(1.5)
    generating = call.rec.last_media_age() < 0.3
    clears_before = len(call.rec.clears)
    barge_at = time.monotonic()
    await call.send_frames(base.load_8k("04_barge_in.wav"))
    await call.silence_until_agent_done(quiet=1.5)
    clear_after = [t - barge_at for t in call.rec.clears[clears_before:]]
    print(
        f"Gemini still generating at barge-in: {generating}; clear after barge-in: "
        + (", ".join(f"{t * 1000:.0f} ms" for t in clear_after) or "none")
    )
    return {"clear sent within 1.5 s of the barge-in starting": bool(clear_after) and clear_after[0] <= 1.5}


async def silence(call: PlaybackCall, settings: Settings) -> dict[str, bool]:
    await call.silence_until_agent_done()
    began = time.monotonic()
    turns: list[float] = []
    last_seen = len(call.rec.media_times)
    expected_turns = settings.inactivity_max_prompts + 1
    limit = (settings.inactivity_prompt_seconds + 15) * (expected_turns + 1)
    while not call.server_closed.is_set() and time.monotonic() - began < limit:
        await call.silence(0.2)
        new = call.rec.media_times[last_seen:]
        previous = call.rec.media_times[last_seen - 1] if last_seen else None
        # A new agent turn starts after 3 s without agent audio (Gemini paces audio, so
        # shorter gaps occur inside one turn).
        if new and (previous is None or new[0] - previous > 3.0):
            turns.append(new[0])
            print(f"agent spoke {new[0] - began:5.1f} s into the silence")
        last_seen = len(call.rec.media_times)
    closed_after = time.monotonic() - began
    print(f"backend closed the stream after {closed_after:.1f} s of caller silence: {call.server_closed.is_set()}")
    return {
        f"{expected_turns} agent turns (check-ins and goodbye)": len(turns) == expected_turns,
        "stream closed by the backend": call.server_closed.is_set(),
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario", choices=["playback_barge_in", "interrupt", "silence"])
    parser.add_argument("--backend", default="http://127.0.0.1:8000")
    parser.add_argument("--jitter-buffer", type=float, default=0.0, help="extra playback delay in seconds")
    args = parser.parse_args()
    settings = Settings()

    call = PlaybackCall(settings, args.backend, args.jitter_buffer)
    token = await call.answer()
    await call.open(token)
    receiver = asyncio.create_task(call.receive_forever())
    try:
        if args.scenario == "playback_barge_in":
            results = await playback_barge_in(call)
        elif args.scenario == "interrupt":
            results = await interrupt(call)
        else:
            results = await silence(call, settings)
        await call.stop()
    finally:
        receiver.cancel()
    transcript = await base.report(call, settings)
    state = await call_state(settings, call.call_sid)
    if args.scenario in ("playback_barge_in", "interrupt"):
        caller_text = " ".join(e["text"].lower() for e in transcript if e["role"] == "caller")
        agent_last = next(
            (e["text"].lower() for e in reversed(transcript) if e["role"] == "agent"),
            "",
        )
        results["barge-in understood (flat tyre)"] = "flat" in caller_text
        results["agent responded to the change"] = any(w in agent_last for w in ("tyre", "tire", "flat"))
    else:
        results["end_reason is inactivity"] = state.get("end_reason") == "inactivity"
    print()
    for name, ok in results.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
