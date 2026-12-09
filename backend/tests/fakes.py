"""A scriptable stand-in for a Gemini Live session.

Behaviour, per session:
* ``send_text`` (the opening prompt) → a greeting: ``greeting_seconds`` of
  agent audio, a transcript, then ``TurnComplete``.
* Every ``respond_after_bytes`` of caller audio → a reply of
  ``reply_seconds`` of audio and ``TurnComplete``.
* ``script`` may replace the automatic behaviour with explicit events to emit
  after the opening prompt (used for interruption tests).
* ``on_caller_audio`` events are emitted once, when the first caller audio
  arrives (used to simulate Gemini's voice activity detection).
* ``handle`` is sent as a session-resumption handle after the greeting;
  ``close_first_after_greeting`` / ``go_away_after_greeting`` then make the
  first session end, so the bridge has to resume on a second one.

Queues are created inside ``__aenter__`` so they belong to the server's event loop.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import numpy as np

from app.voice.gemini_live import (
    AudioOut,
    GeminiLiveError,
    GoAway,
    InputTranscript,
    LiveEvent,
    OutputTranscript,
    ResumptionHandle,
    TurnComplete,
)

GEMINI_OUT_RATE = 24_000


def agent_audio(seconds: float, freq: float = 220.0) -> bytes:
    t = np.arange(int(GEMINI_OUT_RATE * seconds)) / GEMINI_OUT_RATE
    return (6000 * np.sin(2 * np.pi * freq * t)).astype(np.int16).tobytes()


@dataclass
class FakeLiveFactory:
    greeting_seconds: float = 0.2
    reply_seconds: float = 0.2
    respond_after_bytes: int = 16_000 * 2 // 5  # 200 ms of caller audio
    script: list[LiveEvent] | None = None
    connect_error: Exception | None = None
    close_after_greeting: bool = False
    on_caller_audio: list[LiveEvent] | None = None
    handle: str | None = None
    close_first_after_greeting: bool = False
    go_away_after_greeting: float | None = None
    after_tool_response: list[LiveEvent] | None = None
    sessions: list[FakeLiveSession] = field(default_factory=list)

    def __call__(self, config: object) -> FakeLiveSession:
        session = FakeLiveSession(self, config)
        self.sessions.append(session)
        return session


class FakeLiveSession:
    def __init__(self, factory: FakeLiveFactory, config: object) -> None:
        self.factory = factory
        self.config = config
        self.texts: list[str] = []
        self.tool_responses: list = []
        self.tool_responses_received = asyncio.Event()
        self.audio_received = bytearray()
        self.entered = False
        self.closed = False
        self._events: asyncio.Queue[LiveEvent | None] | None = None
        self._since_reply = 0

    async def __aenter__(self) -> FakeLiveSession:
        if self.factory.connect_error:
            raise self.factory.connect_error
        self.entered = True
        self._events = asyncio.Queue()
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.closed = True

    async def _emit_turn(self, seconds: float, text: str) -> None:
        assert self._events is not None
        audio = agent_audio(seconds)
        step = 2400  # 50 ms chunks, like a stream
        for i in range(0, len(audio), step):
            await self._events.put(AudioOut(audio[i : i + step]))
        await self._events.put(OutputTranscript(text))
        await self._events.put(TurnComplete())

    async def send_text(self, text: str) -> None:
        self.texts.append(text)
        assert self._events is not None
        if self.factory.script is not None:
            for event in self.factory.script:
                await self._events.put(event)
            return
        await self._emit_turn(self.factory.greeting_seconds, "Hello, this is RescueRoute.")
        first = self is self.factory.sessions[0]
        if self.factory.handle is not None:
            await self._events.put(ResumptionHandle(self.factory.handle))
        if first and self.factory.go_away_after_greeting is not None:
            await self._events.put(GoAway(self.factory.go_away_after_greeting))
        if self.factory.close_after_greeting or (first and self.factory.close_first_after_greeting):
            await self._events.put(None)

    async def send_audio(self, pcm16k: bytes) -> None:
        if self.factory.connect_error:
            raise GeminiLiveError("not connected")
        assert self._events is not None
        if not self.audio_received and self.factory.on_caller_audio:
            for event in self.factory.on_caller_audio:
                await self._events.put(event)
        self.audio_received += pcm16k
        self._since_reply += len(pcm16k)
        if self.factory.script is None and self._since_reply >= self.factory.respond_after_bytes:
            self._since_reply = 0
            assert self._events is not None
            await self._events.put(InputTranscript("my battery is dead", True))
            await self._emit_turn(self.factory.reply_seconds, "I can help with that.")

    async def send_tool_responses(self, responses) -> None:
        self.tool_responses.extend(responses)
        self.tool_responses_received.set()
        if self.factory.after_tool_response is not None:
            assert self._events is not None
            for event in self.factory.after_tool_response:
                await self._events.put(event)

    async def events(self) -> AsyncIterator[LiveEvent]:
        assert self._events is not None
        while True:
            event = await self._events.get()
            if event is None:
                return
            yield event
