"""The real-time bridge between one Twilio Media Stream and one Gemini Live session.

Four tasks run concurrently for the life of a call::

    Twilio WS ──read──► inbound queue ──send──► Gemini Live
    Twilio WS ◄─write── outbound queue ◄─receive── Gemini Live

* The inbound queue is bounded and drops the *oldest* audio when full, so a
  slow Gemini connection causes a small gap rather than ever-growing delay.
* The outbound queue is bounded and applies backpressure: when Twilio cannot
  keep up, reading from Gemini pauses.
* Only the writer task sends on the Twilio WebSocket, so frames are never
  interleaved.
* All per-call state (resamplers, queues, transcripts, metrics) lives on the
  bridge instance; nothing is shared between calls.

The bridge ends when the caller hangs up, Twilio closes the socket, Gemini
closes the session, ``stop()`` is called, or the maximum call duration passes.
"""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any, Protocol

from fastapi import WebSocket, WebSocketDisconnect
from google.genai import types

from app.agent.instructions import build_system_instruction
from app.config import Settings
from app.utils.logging import get_logger
from app.voice.audio_bridge import InboundConverter, InvalidMediaError, OutboundConverter
from app.voice.call_lifecycle import CallLifecycleStore
from app.voice.gemini_live import (
    AudioOut,
    GeminiLiveError,
    GoAway,
    InputTranscript,
    Interrupted,
    LiveEvent,
    OutputTranscript,
    ToolCallRequest,
    TurnComplete,
    build_live_config,
)

log = get_logger("app.voice.bridge")

INBOUND_QUEUE_FRAMES = 100  # 2 s of 20 ms frames
OUTBOUND_QUEUE_MESSAGES = 1000  # 20 s of agent audio
MAX_FRAMES_PER_SEND = 5  # catch up quickly after a stall by batching up to 100 ms
MAX_BAD_MESSAGES = 50
# Frames louder than this (RMS of 16-bit PCM) count as caller speech for latency
# measurement only; Gemini does its own voice activity detection.
VOICE_RMS_THRESHOLD = 500.0
OPENING_PROMPT = "[Phone system] A caller has just been connected. Greet them now."


class LiveSession(Protocol):
    async def send_audio(self, pcm16k: bytes) -> None: ...
    async def send_text(self, text: str) -> None: ...
    def events(self) -> AsyncIterator[LiveEvent]: ...


LiveSessionFactory = Callable[[types.LiveConnectConfig], AbstractAsyncContextManager[LiveSession]]


@dataclass(frozen=True)
class StreamStart:
    """The parts of Twilio's ``start`` message the bridge needs."""

    stream_sid: str
    call_sid: str
    account_sid: str
    custom_parameters: dict[str, str]

    @classmethod
    def from_message(cls, message: dict[str, Any]) -> StreamStart:
        start = message.get("start")
        if not isinstance(start, dict):
            raise ValueError("start message has no 'start' object")
        stream_sid = start.get("streamSid") or message.get("streamSid")
        call_sid, account_sid = start.get("callSid"), start.get("accountSid")
        if not (isinstance(stream_sid, str) and isinstance(call_sid, str) and isinstance(account_sid, str)):
            raise ValueError("start message is missing streamSid, callSid or accountSid")
        media_format = start.get("mediaFormat") or {}
        if media_format and (media_format.get("encoding"), int(media_format.get("sampleRate", 0))) != (
            "audio/x-mulaw",
            8000,
        ):
            raise ValueError(f"unsupported media format {media_format}")
        params = start.get("customParameters") or {}
        return cls(stream_sid, call_sid, account_sid, {str(k): str(v) for k, v in params.items()})


@dataclass
class CallMetrics:
    started_at: float = field(default_factory=time.monotonic)
    inbound_frames: int = 0
    inbound_dropped: int = 0
    bad_messages: int = 0
    outbound_frames: int = 0
    interruptions: int = 0
    turns: int = 0
    first_audio_ms: float | None = None  # stream start → first agent audio sent to Twilio
    response_latencies_ms: list[float] = field(default_factory=list)

    def summary(self, inbound_convert_us: float) -> dict[str, Any]:
        lat = sorted(self.response_latencies_ms)
        return {
            "duration_s": round(time.monotonic() - self.started_at, 1),
            "inbound_frames": self.inbound_frames,
            "inbound_dropped": self.inbound_dropped,
            "bad_messages": self.bad_messages,
            "outbound_frames": self.outbound_frames,
            "agent_turns": self.turns,
            "interruptions": self.interruptions,
            "first_audio_ms": self.first_audio_ms,
            "response_latency_median_ms": round(statistics.median(lat)) if lat else None,
            "response_latency_p95_ms": round(lat[min(len(lat) - 1, int(len(lat) * 0.95))]) if lat else None,
            "inbound_convert_avg_us": round(inbound_convert_us, 1),
        }


class CallBridge:
    def __init__(
        self,
        *,
        websocket: WebSocket,
        start: StreamStart,
        settings: Settings,
        live_factory: LiveSessionFactory,
        calls: CallLifecycleStore | None,
    ) -> None:
        self.call_sid = start.call_sid
        self.stream_sid = start.stream_sid
        self._ws = websocket
        self._settings = settings
        self._live_factory = live_factory
        self._calls = calls
        self._inbound = InboundConverter()
        self._outbound = OutboundConverter()
        self._inbound_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=INBOUND_QUEUE_FRAMES)
        self._outbound_q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=OUTBOUND_QUEUE_MESSAGES)
        self._stop_requested = asyncio.Event()
        self._stop_reason: str | None = None
        self.metrics = CallMetrics()
        # Turn bookkeeping
        self._last_voice_at: float | None = None
        self._turn_has_audio = False
        self._caller_text: list[str] = []
        self._agent_text: list[str] = []

    # ------------------------------------------------------------------ public

    async def stop(self, reason: str) -> None:
        """Ask the bridge to end (server shutdown, administrative hang-up)."""
        self._stop_reason = self._stop_reason or reason
        self._stop_requested.set()

    async def run(self) -> str:
        """Bridge until the call ends. Returns why it ended."""
        instruction = build_system_instruction(demo_mode=self._settings.demo_mode, tools_enabled=False)
        config = build_live_config(self._settings, system_instruction=instruction)
        reason = "unknown"
        try:
            async with self._live_factory(config) as live:
                await self._record(stage="conversation", stream_sid=self.stream_sid)
                await live.send_text(OPENING_PROMPT)
                reason = await self._run_tasks(live)
        except GeminiLiveError as exc:
            log.error("bridge.gemini_unavailable", error=str(exc))
            reason = "gemini_unavailable"
        finally:
            summary = self.metrics.summary(self._inbound.average_convert_us)
            log.info("bridge.ended", reason=reason, **summary)
            await self._record(stage="ended", end_reason=reason, **{f"m_{k}": v for k, v in summary.items()})
        return reason

    # ------------------------------------------------------------------ orchestration

    async def _run_tasks(self, live: LiveSession) -> str:
        tasks: dict[asyncio.Task[str], str] = {
            asyncio.create_task(self._read_twilio(), name="twilio_reader"): "twilio_reader",
            asyncio.create_task(self._send_to_gemini(live), name="gemini_sender"): "gemini_sender",
            asyncio.create_task(self._receive_from_gemini(live), name="gemini_receiver"): "gemini_receiver",
            asyncio.create_task(self._write_twilio(), name="twilio_writer"): "twilio_writer",
            asyncio.create_task(self._wait_for_stop(), name="stop_watch"): "stop_watch",
        }
        try:
            done, _ = await asyncio.wait(
                tasks, timeout=self._settings.max_call_duration_seconds, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                return "max_duration"
            finished = done.pop()
            try:
                return finished.result()
            except (WebSocketDisconnect, ConnectionError):
                return "websocket_closed"
            except Exception as exc:
                log.exception("bridge.task_failed", task=tasks[finished], error_type=type(exc).__name__)
                return f"error:{tasks[finished]}"
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _wait_for_stop(self) -> str:
        await self._stop_requested.wait()
        return self._stop_reason or "stopped"

    # ------------------------------------------------------------------ Twilio → Gemini

    async def _read_twilio(self) -> str:
        while True:
            try:
                raw = await self._ws.receive_text()
            except WebSocketDisconnect:
                return "websocket_closed"
            try:
                message = json.loads(raw)
                event = message["event"]
            except (ValueError, KeyError, TypeError):
                if self._bad_message():
                    return "malformed_stream"
                continue

            if event == "media":
                media = message.get("media") or {}
                if media.get("track", "inbound") != "inbound":
                    continue
                try:
                    pcm16k = self._inbound.convert(media["payload"])
                except (InvalidMediaError, KeyError, TypeError):
                    if self._bad_message():
                        return "malformed_stream"
                    continue
                self.metrics.inbound_frames += 1
                if self._inbound.last_rms >= VOICE_RMS_THRESHOLD:
                    self._last_voice_at = time.monotonic()
                self._enqueue_inbound(pcm16k)
            elif event == "stop":
                return "caller_hangup"
            elif event == "mark":
                self._on_mark((message.get("mark") or {}).get("name"))
            elif event == "dtmf":
                log.info("bridge.dtmf", digit=(message.get("dtmf") or {}).get("digit"))

    def _bad_message(self) -> bool:
        self.metrics.bad_messages += 1
        if self.metrics.bad_messages in (1, MAX_BAD_MESSAGES):
            log.warning("bridge.bad_message", count=self.metrics.bad_messages)
        return self.metrics.bad_messages >= MAX_BAD_MESSAGES

    def _enqueue_inbound(self, pcm16k: bytes) -> None:
        if self._inbound_q.full():
            # Keep the newest audio: late audio is worse than a tiny gap.
            self._inbound_q.get_nowait()
            self.metrics.inbound_dropped += 1
            if self.metrics.inbound_dropped % 50 == 1:
                log.warning("bridge.inbound_backpressure", dropped=self.metrics.inbound_dropped)
        self._inbound_q.put_nowait(pcm16k)

    async def _send_to_gemini(self, live: LiveSession) -> str:
        while True:
            chunk = [await self._inbound_q.get()]
            while len(chunk) < MAX_FRAMES_PER_SEND and not self._inbound_q.empty():
                chunk.append(self._inbound_q.get_nowait())
            await live.send_audio(b"".join(chunk))

    # ------------------------------------------------------------------ Gemini → Twilio

    async def _receive_from_gemini(self, live: LiveSession) -> str:
        async for event in live.events():
            if isinstance(event, AudioOut):
                await self._on_agent_audio(event.pcm)
            elif isinstance(event, Interrupted):
                await self._on_interrupted()
            elif isinstance(event, InputTranscript):
                self._caller_text.append(event.text)
            elif isinstance(event, OutputTranscript):
                self._agent_text.append(event.text)
            elif isinstance(event, TurnComplete):
                await self._on_turn_complete()
            elif isinstance(event, GoAway):
                log.warning("bridge.gemini_go_away", time_left_s=event.time_left_seconds)
            elif isinstance(event, ToolCallRequest):
                # No tools are declared before Phase 5; refuse anything unexpected.
                log.warning("bridge.unexpected_tool_call", names=[c.name for c in event.calls])
        return "gemini_closed"

    async def _on_agent_audio(self, pcm24k: bytes) -> None:
        now = time.monotonic()
        if not self._turn_has_audio:
            self._turn_has_audio = True
            if self.metrics.first_audio_ms is None:
                self.metrics.first_audio_ms = round((now - self.metrics.started_at) * 1000)
            elif self._last_voice_at is not None and now - self._last_voice_at < 10:
                latency = round((now - self._last_voice_at) * 1000)
                self.metrics.response_latencies_ms.append(latency)
                log.info("bridge.response_latency", latency_ms=latency)
        for payload in self._outbound.convert(pcm24k):
            await self._send_media(payload)

    async def _send_media(self, payload: str) -> None:
        await self._outbound_q.put({"event": "media", "streamSid": self.stream_sid, "media": {"payload": payload}})
        self.metrics.outbound_frames += 1

    async def _on_turn_complete(self) -> None:
        for payload in self._outbound.flush():
            await self._send_media(payload)
        self.metrics.turns += 1
        self._turn_has_audio = False
        await self._flush_transcripts()

    async def _on_interrupted(self) -> None:
        """Caller barged in: drop every queued agent frame and tell Twilio to stop playback."""
        dropped = 0
        while not self._outbound_q.empty():
            self._outbound_q.get_nowait()
            dropped += 1
        self._outbound.reset()
        await self._outbound_q.put({"event": "clear", "streamSid": self.stream_sid})
        self.metrics.interruptions += 1
        self._turn_has_audio = False
        log.info("bridge.interrupted", dropped_frames=dropped)
        await self._flush_transcripts(agent_suffix=" [interrupted]")

    def _on_mark(self, name: str | None) -> None:
        log.debug("bridge.mark", name=name)

    async def _write_twilio(self) -> str:
        while True:
            message = await self._outbound_q.get()
            try:
                await self._ws.send_text(json.dumps(message))
            except (WebSocketDisconnect, RuntimeError):
                return "websocket_closed"

    # ------------------------------------------------------------------ bookkeeping

    async def _flush_transcripts(self, agent_suffix: str = "") -> None:
        caller, agent = "".join(self._caller_text).strip(), "".join(self._agent_text).strip()
        self._caller_text.clear()
        self._agent_text.clear()
        if caller:
            log.debug("transcript.caller", text=caller)
            await self._store_transcript("caller", caller)
        if agent:
            log.debug("transcript.agent", text=agent + agent_suffix)
            await self._store_transcript("agent", agent + agent_suffix)

    async def _store_transcript(self, role: str, text: str) -> None:
        if self._calls is None:
            return
        try:
            await self._calls.append_transcript(self.call_sid, role, text)
        except Exception as exc:  # noqa: BLE001 - storage problems must not break the call
            log.warning("bridge.transcript_store_failed", error_type=type(exc).__name__)

    async def _record(self, **fields: object) -> None:
        if self._calls is None:
            return
        try:
            await self._calls.set_fields(self.call_sid, **fields)
        except Exception as exc:  # noqa: BLE001 - storage problems must not break the call
            log.warning("bridge.record_failed", error_type=type(exc).__name__)
