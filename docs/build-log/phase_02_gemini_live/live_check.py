"""Automated Phase 2 check against the real Gemini Live API (no microphone needed).

Streams pre-recorded spoken prompts to Gemini Live in real time, exactly like a
microphone would (20 ms PCM16 frames at 16 kHz, then continuous silence), and
checks that Gemini:

1. greets the caller with audio,
2. understands spoken audio (input transcription mentions "battery"),
3. answers with generated audio,
4. keeps context across turns (second answer mentions "battery").

Uses your GOOGLE_API_KEY and makes one short Live session (a few cents at most).

    powershell.exe -NoProfile -File docs/build-log/phase_02_gemini_live/generate_test_audio.ps1
    backend/.venv/Scripts/python docs/build-log/phase_02_gemini_live/live_check.py
"""

from __future__ import annotations

import asyncio
import sys
import time
from dataclasses import dataclass, field

from _common import CHUNK_MS, PHASE_DIR, chunks, read_wav_as_pcm16, silence, write_wav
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
    LiveEvent,
    OutputTranscript,
    TurnComplete,
    build_live_config,
    create_client,
)

AUDIO_DIR = PHASE_DIR / "test_audio"
OUT_DIR = PHASE_DIR / "output"
TURN_TIMEOUT_S = 30.0


@dataclass
class TurnResult:
    name: str
    heard: str = ""
    said: str = ""
    audio: bytearray = field(default_factory=bytearray)
    first_audio_latency_ms: float | None = None

    @property
    def audio_seconds(self) -> float:
        return len(self.audio) / 2 / OUTPUT_SAMPLE_RATE


async def run_turn(
    live: GeminiLiveSession,
    events: asyncio.Queue[LiveEvent],
    name: str,
    *,
    speech: bytes | None = None,
    text: str | None = None,
) -> TurnResult:
    result = TurnResult(name)
    while not events.empty():  # discard anything left over from the previous turn
        events.get_nowait()

    stop_silence = asyncio.Event()
    # When the caller finished speaking; latency is measured from here.
    end_of_input: list[float] = []

    async def stream_audio() -> None:
        # Real-time pacing, then keep the line "open" with silence like a phone call.
        for frame in chunks(speech or b"", INPUT_SAMPLE_RATE):
            await live.send_audio(frame)
            await asyncio.sleep(CHUNK_MS / 1000)
        end_of_input.append(time.perf_counter())
        while not stop_silence.is_set():
            await live.send_audio(silence(INPUT_SAMPLE_RATE))
            await asyncio.sleep(CHUNK_MS / 1000)

    sender: asyncio.Task[None] | None = None
    if text is not None:
        await live.send_text(text)
        end_of_input.append(time.perf_counter())
    else:
        sender = asyncio.create_task(stream_audio())

    try:
        async with asyncio.timeout(TURN_TIMEOUT_S):
            while True:
                event = await events.get()
                if isinstance(event, AudioOut):
                    if result.first_audio_latency_ms is None and end_of_input:
                        result.first_audio_latency_ms = round((time.perf_counter() - end_of_input[0]) * 1000)
                    result.audio += event.pcm
                elif isinstance(event, InputTranscript):
                    result.heard += event.text
                elif isinstance(event, OutputTranscript):
                    result.said += event.text
                elif isinstance(event, TurnComplete) and result.audio:
                    break
    finally:
        stop_silence.set()
        if sender:
            await sender
    write_wav(OUT_DIR / f"{name}.wav", bytes(result.audio), OUTPUT_SAMPLE_RATE)
    return result


async def main() -> int:
    settings = Settings()
    configure_logging("WARNING")
    missing = settings.missing_for("gemini")
    if missing:
        print("Missing: " + ", ".join(missing))
        return 2
    prompts = sorted(AUDIO_DIR.glob("*.wav"))
    if len(prompts) < 2:
        print(f"No test audio in {AUDIO_DIR}. Run generate_test_audio.ps1 first.")
        return 2

    instruction = build_system_instruction(demo_mode=True, tools_enabled=False)
    config = build_live_config(settings, system_instruction=instruction)
    events: asyncio.Queue[LiveEvent] = asyncio.Queue()
    results: list[TurnResult] = []
    try:
        async with GeminiLiveSession(create_client(settings), settings.gemini_live_model, config) as live:
            print(f"Connected to {settings.gemini_live_model} in {live.connect_latency_ms} ms")

            async def pump() -> None:
                async for event in live.events():
                    await events.put(event)

            receiver = asyncio.create_task(pump())
            try:
                greet = "A caller has just connected. Greet them."
                results.append(await run_turn(live, events, "00_greeting", text=greet))
                for wav in prompts[:2]:
                    speech = read_wav_as_pcm16(wav, INPUT_SAMPLE_RATE)
                    results.append(await run_turn(live, events, wav.stem, speech=speech))
            finally:
                receiver.cancel()
    except GeminiLiveError as exc:
        print(f"FAIL  Gemini Live session: {exc}")
        return 1
    except TimeoutError:
        print(f"FAIL  no complete answer within {TURN_TIMEOUT_S:.0f} s (turn {len(results)})")
        return 1

    for r in results:
        print(f"\n[{r.name}] audio {r.audio_seconds:.1f} s, first audio after {r.first_audio_latency_ms} ms")
        if r.heard:
            print(f"  caller: {r.heard.strip()}")
        print(f"  agent:  {r.said.strip()}")

    greeting, battery, context = results
    checks = {
        "greeting returned audio": greeting.audio_seconds > 0.5,
        "spoken input understood (transcript mentions battery)": "battery" in battery.heard.lower(),
        "spoken reply generated": battery.audio_seconds > 0.5,
        "context kept across turns (reply mentions battery)": "battery" in context.said.lower(),
    }
    print()
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print(f"\nAgent audio saved in {OUT_DIR}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
