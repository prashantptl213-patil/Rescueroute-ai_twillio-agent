"""Phase 5 simulator: a complete roadside booking by voice, with the real Gemini agent and tools.

The simulated caller answers whatever the agent just asked: after each agent
turn it reads the agent's words from the transcript the backend stored in
Redis and picks the matching recorded answer (safety, problem, vehicle,
location, confirmations). It then checks what the *backend* recorded: the
tool log, the workflow state, and the booking.

    powershell.exe -NoProfile -File docs/build-log/phase_05_agent_tools/generate_test_audio.ps1
    backend/.venv/Scripts/python docs/build-log/phase_05_agent_tools/booking_sim.py
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path

PHASE4 = Path(__file__).resolve().parent.parent / "phase_04_interruptions"
sys.path.insert(0, str(PHASE4))

import turn_sim  # noqa: E402
from app.agent.state import state_key  # noqa: E402
from app.config import Settings  # noqa: E402
from app.voice.call_lifecycle import tool_log_key, transcript_key  # noqa: E402
from redis.asyncio import Redis  # noqa: E402

base = turn_sim.base
base.AUDIO_DIR = Path(__file__).resolve().parent / "test_audio"
base.OUT_DIR = Path(__file__).resolve().parent / "output"
MAX_TURNS = 14

# (answer file, pattern in the agent's last words that it answers), checked in order.
ANSWERS = [
    ("yes_book.wav", re.compile(r"\b(book (it|this|that)|like me to book|go ahead|proceed|press 1|press one)\b", re.I)),
    (
        "yes_correct.wav",
        re.compile(
            r"(is that (the )?(right|correct)|correct (location|address|place)\?|confirm (if|that|the|your)|"
            r"(does|did) (that|this) (sound|look) right|works for you|is this where|are you (at|near|by|on) |\bis (it|that|this) (the|at|on|near|by) )",
            re.I,
        ),
    ),
    ("thanks.wav", re.compile(r"\b(anything else|help with today|reference)\b", re.I)),
    ("problem.wav", re.compile(r"\b(issue|problem|wrong|happen(ed|ing)?|trouble|going on)\b", re.I)),
    ("location.wav", re.compile(r"\b(where|location|address|located)\b", re.I)),
    ("vehicle.wav", re.compile(r"\b(make|model|vehicle|colou?r|car)\b", re.I)),
    ("safe.wav", re.compile(r"\b(safe|danger)\b", re.I)),
]


async def read_redis(settings: Settings, call_sid: str) -> tuple[list[dict], list[dict], dict]:
    redis = Redis.from_url(settings.redis_url.get_secret_value(), decode_responses=True)
    try:
        transcript = [json.loads(x) for x in await redis.lrange(transcript_key(call_sid), 0, -1)]
        tools = [json.loads(x) for x in await redis.lrange(tool_log_key(call_sid), 0, -1)]
        raw = await redis.get(state_key(call_sid))
        return transcript, tools, json.loads(raw) if raw else {}
    finally:
        await redis.aclose()


def choose_answer(agent_said: str, used: dict[str, int]) -> str | None:
    for name, pattern in ANSWERS:
        if pattern.search(agent_said) and used.get(name, 0) < 2:
            return name
    return None


async def converse(call: turn_sim.PlaybackCall, settings: Settings) -> list[str]:
    used: dict[str, int] = {}
    sent: list[str] = []
    await call.silence_until_agent_done(limit_s=40)
    for _ in range(MAX_TURNS):
        transcript, _, state = await read_redis(settings, call.call_sid)
        agent_said = next((e["text"] for e in reversed(transcript) if e["role"] == "agent"), "")
        answer = choose_answer(agent_said[-300:], used)
        if answer is None:
            print(f"  (no scripted answer for: {agent_said[-120:]!r})")
            break
        used[answer] = used.get(answer, 0) + 1
        sent.append(answer)
        print(f"caller -> {answer}")
        speech_ended = await call.send_frames(base.load_8k(answer))
        latency = await call.silence_until_agent_done(speech_ended=speech_ended, quiet=2.5, limit_s=40)
        print(f"   agent replied after {latency * 1000:.0f} ms" if latency else "   agent did not reply")
        if answer == "thanks.wav":
            break
    return sent


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    settings = Settings()
    call = turn_sim.PlaybackCall(settings, args.backend)
    token = await call.answer()
    await call.open(token)
    receiver = asyncio.create_task(call.receive_forever())
    started = time.monotonic()
    try:
        await converse(call, settings)
        await call.stop()
    finally:
        receiver.cancel()
    await base.report(call, settings)
    _, tools, state = await read_redis(settings, call.call_sid)
    print(f"\nCall length: {time.monotonic() - started:.0f} s")
    print("Tool calls recorded by the backend:")
    for entry in tools:
        print(f"  {entry['tool']:<26} {entry['status']:<18} {entry['duration_ms']:>7.1f} ms  stage={entry['stage']}")
    print("Final workflow state:", json.dumps({k: state.get(k) for k in (
        "stage", "safety", "service_category", "vehicle", "location", "booking_reference", "booking_status"
    )}, default=str))
    names = [e["tool"] for e in tools]
    ok_tools = {e["tool"] for e in tools if e["status"] == "ok"}
    results = {
        "safety recorded": state.get("safety") == "safe",
        "service classified as battery": state.get("service_category") == "battery",
        "vehicle recorded (Honda)": "honda" in json.dumps(state.get("vehicle") or {}).lower(),
        "location confirmed (Holyoke)": "holyoke" in json.dumps(state.get("location") or {}).lower(),
        "providers searched": "find_available_providers" in ok_tools,
        "quote generated": "generate_quote" in ok_tools,
        "caller confirmation accepted by the server": "confirm_booking" in ok_tools,
        "booking created with a reference": bool(state.get("booking_reference")),
        "confirm_booking called before create_booking": (
            "create_booking" not in names or names.index("confirm_booking") < names.index("create_booking")
            if "confirm_booking" in names
            else False
        ),
    }
    transcript, _, _ = await read_redis(settings, call.call_sid)
    reference = state.get("booking_reference") or "@@none@@"
    # The agent may read the reference as words ("R R Y nine two two T K"): map number words to digits.
    numbers = "ZERO ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE".split()
    words = " ".join(e["text"] for e in transcript if e["role"] == "agent").upper()
    words = re.sub(r"\b(" + "|".join(numbers) + r")\b", lambda w: str(numbers.index(w.group(1))), words)
    spoken = re.sub(r"[^A-Z0-9]", "", re.sub(r"\b(DASH|HYPHEN)\b", "", words))
    results["agent told the caller the reference"] = reference.replace("-", "") in spoken
    # Phase 11: the caller is told up front that this is an AI, and before booking that it is simulated.
    agent_turns = [e["text"] for e in transcript if e["role"] == "agent"]
    first = agent_turns[0].lower() if agent_turns else ""
    results["agent disclosed it is an AI in its first turn"] = bool(
        re.search(r"\b(ai|a\.i\.|artificial intelligence|virtual assistant|automated)\b", first)
    )
    results["agent said providers or prices are simulated"] = any(
        re.search(r"\b(simulated|demonstration|demo)\b", t.lower()) for t in agent_turns
    )
    print()
    for name, ok in results.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
