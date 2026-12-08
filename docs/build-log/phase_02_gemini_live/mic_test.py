"""Talk to Gemini Live through your microphone and speakers (Phase 2).

    backend/.venv/Scripts/python -m pip install -r docs/build-log/phase_02_gemini_live/requirements.txt
    backend/.venv/Scripts/python docs/build-log/phase_02_gemini_live/mic_test.py
    backend/.venv/Scripts/python docs/build-log/phase_02_gemini_live/mic_test.py --half-duplex   # laptop speakers
    backend/.venv/Scripts/python docs/build-log/phase_02_gemini_live/mic_test.py --check-devices # no API call

Use headphones: with speakers, the microphone hears the agent and Gemini
treats that as you interrupting. If you must use speakers, --half-duplex sends
silence while the agent is talking (you then cannot interrupt it).

Press Ctrl+C to end. The session also ends after --seconds (default 300).
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import contextlib
import sys
import threading

import numpy as np
import sounddevice as sd
import soxr
from _common import CHUNK_MS
from app.agent.instructions import build_system_instruction
from app.config import Settings
from app.utils.logging import configure_logging
from app.voice.gemini_live import (
    INPUT_SAMPLE_RATE,
    OUTPUT_SAMPLE_RATE,
    AudioOut,
    GeminiLiveError,
    GeminiLiveSession,
    InputTranscript,
    Interrupted,
    OutputTranscript,
    TurnComplete,
    build_live_config,
    create_client,
)

MIC_QUEUE_FRAMES = 50  # 1 s of 20 ms frames; older frames are dropped if Gemini falls behind


class Playback:
    """Thread-safe buffer between the asyncio loop and the PortAudio output callback."""

    def __init__(self, device_rate: int) -> None:
        self._lock = threading.Lock()
        self._buffer: collections.deque[np.ndarray] = collections.deque()
        self._pending = np.zeros(0, dtype=np.int16)
        self._resampler = soxr.ResampleStream(OUTPUT_SAMPLE_RATE, device_rate, 1, dtype="int16", quality="LQ")

    def add(self, pcm24k: bytes) -> None:
        samples = self._resampler.resample_chunk(np.frombuffer(pcm24k, dtype=np.int16))
        with self._lock:
            self._buffer.append(samples)

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()
            self._pending = np.zeros(0, dtype=np.int16)
        self._resampler.clear()

    @property
    def playing(self) -> bool:
        with self._lock:
            return bool(self._buffer) or self._pending.size > 0

    def callback(self, outdata: np.ndarray, frames: int, _time: object, _status: object) -> None:
        out = np.zeros(frames, dtype=np.int16)
        filled = 0
        with self._lock:
            while filled < frames:
                if self._pending.size == 0:
                    if not self._buffer:
                        break
                    self._pending = self._buffer.popleft()
                take = min(frames - filled, self._pending.size)
                out[filled : filled + take] = self._pending[:take]
                self._pending = self._pending[take:]
                filled += take
        outdata[:, 0] = out


def device_rate(kind: str) -> int:
    return int(sd.query_devices(kind=kind)["default_samplerate"])


def check_devices() -> int:
    for kind in ("input", "output"):
        info = sd.query_devices(kind=kind)
        print(f"{kind:6}: {info['name']} @ {int(info['default_samplerate'])} Hz")
    with sd.InputStream(channels=1, dtype="int16", samplerate=device_rate("input")) as stream:
        data, _ = stream.read(device_rate("input") // 2)
    level = int(np.abs(data).max())
    print(f"Microphone opened; peak level over 0.5 s: {level} (speak to see it rise)")
    with sd.OutputStream(channels=1, dtype="int16", samplerate=device_rate("output")):
        pass
    print("Speaker opened.")
    return 0


async def converse(settings: Settings, args: argparse.Namespace) -> int:
    loop = asyncio.get_running_loop()
    mic_rate, out_rate = device_rate("input"), device_rate("output")
    mic_frames: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=MIC_QUEUE_FRAMES)
    dropped = 0

    def on_mic(indata: np.ndarray, _frames: int, _time: object, _status: object) -> None:
        def put(frame: np.ndarray) -> None:
            nonlocal dropped
            if mic_frames.full():  # backpressure: keep the newest audio
                mic_frames.get_nowait()
                dropped += 1
            mic_frames.put_nowait(frame)

        loop.call_soon_threadsafe(put, indata[:, 0].copy())

    playback = Playback(out_rate)
    mic_resampler = soxr.ResampleStream(mic_rate, INPUT_SAMPLE_RATE, 1, dtype="int16", quality="LQ")
    instruction = build_system_instruction(demo_mode=settings.demo_mode, tools_enabled=False)
    config = build_live_config(settings, system_instruction=instruction)

    async with GeminiLiveSession(create_client(settings), settings.gemini_live_model, config) as live:
        print(f"Connected to {settings.gemini_live_model} ({live.connect_latency_ms} ms). Speak now; Ctrl+C to end.\n")

        stats = {"agent_audio_bytes": 0, "mic_frames_sent": 0}

        async def send_mic() -> None:
            while True:
                frame = await mic_frames.get()
                pcm = mic_resampler.resample_chunk(frame)
                if args.half_duplex and playback.playing:
                    pcm = np.zeros_like(pcm)
                if pcm.size:
                    await live.send_audio(pcm.tobytes())
                    stats["mic_frames_sent"] += 1

        async def receive() -> None:
            heard: list[str] = []
            said: list[str] = []
            async for event in live.events():
                if isinstance(event, AudioOut):
                    stats["agent_audio_bytes"] += len(event.pcm)
                    playback.add(event.pcm)
                elif isinstance(event, InputTranscript):
                    heard.append(event.text)
                elif isinstance(event, OutputTranscript):
                    said.append(event.text)
                elif isinstance(event, Interrupted):
                    playback.clear()
                    print("  (you interrupted; agent audio cleared)")
                elif isinstance(event, TurnComplete):
                    if heard:
                        print(f"You:   {''.join(heard).strip()}")
                    if said:
                        print(f"Agent: {''.join(said).strip()}\n")
                    heard, said = [], []

        block = out_rate * CHUNK_MS // 1000
        with (
            sd.InputStream(
                channels=1, dtype="int16", samplerate=mic_rate, blocksize=mic_rate * CHUNK_MS // 1000, callback=on_mic
            ),
            sd.OutputStream(
                channels=1, dtype="int16", samplerate=out_rate, blocksize=block, callback=playback.callback
            ),
        ):
            await live.send_text("A caller has just connected. Greet them.")
            tasks = [asyncio.create_task(send_mic()), asyncio.create_task(receive())]
            try:
                done, _ = await asyncio.wait(tasks, timeout=args.seconds, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()  # surface errors
                if not done:
                    print(f"\nTime limit of {args.seconds} s reached.")
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        agent_seconds = stats["agent_audio_bytes"] / 2 / OUTPUT_SAMPLE_RATE
        print(f"Sent {stats['mic_frames_sent']} microphone frames; received {agent_seconds:.1f} s of agent audio.")
    if dropped:
        print(f"Dropped {dropped} microphone frames because sending fell behind.")
    print("Session closed.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--half-duplex", action="store_true", help="mute the mic while the agent speaks")
    parser.add_argument("--check-devices", action="store_true", help="open mic and speaker, no API call")
    args = parser.parse_args()

    if args.check_devices:
        return check_devices()
    settings = Settings()
    configure_logging("WARNING")
    if settings.missing_for("gemini"):
        print("Missing: " + ", ".join(settings.missing_for("gemini")))
        return 2
    try:
        return asyncio.run(converse(settings, args))
    except KeyboardInterrupt:
        print("\nEnded by user.")
        return 0
    except GeminiLiveError as exc:
        print(f"Gemini Live error: {exc}")
        return 1
    except sd.PortAudioError as exc:
        print(f"Audio device error: {exc}. Run with --check-devices.")
        return 1


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        sys.exit(main())
