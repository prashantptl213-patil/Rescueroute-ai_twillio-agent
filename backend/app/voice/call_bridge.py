"""The real-time bridge between one Twilio Media Stream and Gemini Live.

Tasks for the life of a call::

    Twilio WS ──read──► inbound queue ──send──► Gemini Live      ┐ one pair per Gemini
    Twilio WS ◄─write── outbound queue ◄─receive── Gemini Live   ┘ connection (resumable)
    turn watchdog: silence check-ins, time-limit wrap-up, ending after a goodbye

The Twilio side (reader, writer) and the watchdog live as long as the call.
The Gemini side is run by a supervisor that reconnects with the latest
session-resumption handle when Gemini sends ``GoAway`` or drops the
connection, so the caller stays on the line.

* The inbound queue is bounded and drops the *oldest* audio when full, so a
  slow Gemini connection causes a small gap rather than ever-growing delay.
* The outbound queue is bounded and applies backpressure: when Twilio cannot
  keep up, reading from Gemini pauses.
* Only the writer task sends on the Twilio WebSocket, so frames are never
  interleaved.
* All per-call state (resamplers, queues, transcripts, metrics) lives on the
  bridge instance; nothing is shared between calls.

Barge-in: Gemini's ``Interrupted`` only covers audio it is still generating.
Audio already generated may still be queued here or buffered at Twilio, so the
bridge also treats Gemini's voice-activity ``SpeechStarted`` as a barge-in
whenever the caller is hearing agent audio (tracked with Twilio marks; see
``turn_taking.py``) and sends ``clear``.

The bridge ends when the caller hangs up, Twilio closes the socket, Gemini
cannot be (re)connected, ``stop()`` is called, a goodbye has finished playing,
or the maximum call duration passes.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import statistics
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any, Protocol

from fastapi import WebSocket, WebSocketDisconnect
from google.genai import types

from app.agent.confirmation import CallerInputLog
from app.agent.instructions import build_system_instruction
from app.agent.state import CallState
from app.config import Settings
from app.tools.context import ToolContext
from app.tools.setup import AgentTools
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
    ResumptionHandle,
    SpeechEnded,
    SpeechStarted,
    ToolCallCancelled,
    ToolCallRequest,
    TurnComplete,
    build_live_config,
)
from app.voice.tool_runner import ToolRunner
from app.voice.turn_taking import PlaybackTracker, SilenceMonitor

log = get_logger("app.voice.bridge")

INBOUND_QUEUE_FRAMES = 100  # 2 s of 20 ms frames
OUTBOUND_QUEUE_MESSAGES = 1000  # 20 s of agent audio
MAX_FRAMES_PER_SEND = 5  # catch up quickly after a stall by batching up to 100 ms
MAX_BAD_MESSAGES = 50
# Frames louder than this (RMS of 16-bit PCM) count as caller speech for latency
# measurement only; Gemini does its own voice activity detection.
VOICE_RMS_THRESHOLD = 500.0
OPENING_PROMPT = "[Phone system] A caller has just been connected. Greet them now."
SILENCE_PROMPT = (
    "[Phone system] The caller has said nothing for {seconds} seconds. Briefly and kindly check "
    "whether they are still there and can hear you."
)
SILENCE_GOODBYE = (
    "[Phone system] The caller is still silent. Say one short goodbye sentence, mention they can "
    "call back any time, and do not ask a question. The call will then end."
)
WRAP_UP_NOTICE = (
    "[Phone system] This call reaches its time limit in about {seconds} seconds. Briefly summarise "
    "what has been arranged, tell the caller they can call back, and say goodbye."
)
WATCHDOG_INTERVAL_S = 0.25
END_AFTER_GOODBYE_LIMIT_S = 20.0  # stop waiting for the goodbye to finish playing after this
WRAP_UP_GRACE_S = 15.0  # deliver the wrap-up notice even if the agent is still busy after this
MAX_RESUMPTIONS = 3
TOOL_DRAIN_S = 5.0  # at call end, how long to wait for a running tool to finish
GO_AWAY_DEFAULT_S = 5.0
GO_AWAY_MARGIN_S = 2.0


class LiveSession(Protocol):
    async def send_audio(self, pcm16k: bytes) -> None: ...
    async def send_text(self, text: str) -> None: ...
    async def send_tool_responses(self, responses: list[types.FunctionResponse]) -> None: ...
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
    barge_ins_during_playback: int = 0  # cleared audio Gemini had already finished generating
    stale_messages_dropped: int = 0
    silence_prompts: int = 0
    resumptions: int = 0
    first_audio_ms: float | None = None  # stream start → first agent audio sent to Twilio
    gemini_connect_ms: float | None = None  # opening the first Gemini Live session
    response_latencies_ms: list[float] = field(default_factory=list)
    # Interruption detected → "clear" written to Twilio's socket (playback stops at Twilio's end).
    interruption_clear_ms: list[float] = field(default_factory=list)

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
            "barge_ins_during_playback": self.barge_ins_during_playback,
            "stale_messages_dropped": self.stale_messages_dropped,
            "silence_prompts": self.silence_prompts,
            "resumptions": self.resumptions,
            "first_audio_ms": self.first_audio_ms,
            "gemini_connect_ms": self.gemini_connect_ms,
            "interruption_clear_median_ms": (
                round(statistics.median(self.interruption_clear_ms), 1) if self.interruption_clear_ms else None
            ),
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
        tools: AgentTools | None = None,
        caller: str = "anonymous",
        caller_key: str | None = None,
        channel: str = "phone",  # "phone" (Twilio) or "web" (browser call: no number to text or transfer)
    ) -> None:
        self.call_sid = start.call_sid
        self.channel = channel
        self.stream_sid = start.stream_sid
        self._ws = websocket
        self._settings = settings
        self._live_factory = live_factory
        self._clear_requested_at: float | None = None
        self._calls = calls
        self._tools = tools
        self._caller = caller
        self._caller_key = caller_key
        self._tool_runner: ToolRunner | None = None
        self.caller_input = CallerInputLog()
        self._inbound = InboundConverter()
        self._outbound = OutboundConverter()
        self._inbound_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=INBOUND_QUEUE_FRAMES)
        # (generation, message): the writer drops messages from an older generation (None: never dropped).
        self._outbound_q: asyncio.Queue[tuple[int | None, dict[str, Any]]] = asyncio.Queue(
            maxsize=OUTBOUND_QUEUE_MESSAGES
        )
        self._stop_requested = asyncio.Event()
        self._stop_reason: str | None = None
        self.metrics = CallMetrics()
        # Turn-taking
        self._playback = PlaybackTracker()
        self._silence = SilenceMonitor(
            prompt_after_s=settings.inactivity_prompt_seconds,
            max_prompts=settings.inactivity_max_prompts,
            last_activity=self.metrics.started_at,
        )
        self._caller_speaking = False
        self._mute_rest_of_turn = False  # caller barged in while Gemini was still generating
        self._ending: tuple[str, float] | None = None  # (reason, give-up time)
        self._ending_turn_done = False
        self._ending_cancellable = False
        self._wrap_up_sent = False
        max_s, wrap_s = settings.max_call_duration_seconds, settings.call_wrap_up_seconds
        self._wrap_up_at: float | None = max_s - wrap_s if wrap_s < max_s else None
        # Gemini connection
        self._live: LiveSession | None = None
        self._resume_handle: str | None = None
        self._reconnect_now = asyncio.Event()
        self._reconnect_after_turn = False
        self._go_away_timer: asyncio.TimerHandle | None = None
        # Transcripts and latency
        self._last_voice_at: float | None = None
        self._turn_has_audio = False
        self._caller_text: list[str] = []
        self._agent_text: list[str] = []

    # ------------------------------------------------------------------ public

    async def stop(self, reason: str) -> None:
        """Ask the bridge to end now (server shutdown, administrative hang-up)."""
        self._stop_reason = self._stop_reason or reason
        self._stop_requested.set()

    def end_after_current_turn(self, reason: str, *, cancellable: bool = False) -> None:
        """End the call once the agent's current (or next) turn has finished playing.

        Used after a goodbye. ``cancellable`` endings are abandoned if the caller
        speaks again (for example a silence goodbye to someone who was only quiet).
        """
        if self._ending is None:
            self._ending = (reason, time.monotonic() + END_AFTER_GOODBYE_LIMIT_S)
            self._ending_turn_done = False
            self._ending_cancellable = cancellable
            log.info("bridge.ending", reason=reason)

    async def run(self) -> str:
        """Bridge until the call ends. Returns why it ended."""
        reason = "unknown"
        try:
            if self._tools is not None:
                self._tool_runner = await self._start_tools(self._tools)
            reason = await self._run_tasks()
        finally:
            if self._tool_runner is not None:
                await self._stop_tools(self._tool_runner)
            if self._go_away_timer is not None:
                self._go_away_timer.cancel()
            summary = self.metrics.summary(self._inbound.average_convert_us)
            log.info("bridge.ended", reason=reason, **summary)
            await self._record(stage="ended", end_reason=reason, **{f"m_{k}": v for k, v in summary.items()})
        return reason

    # ------------------------------------------------------------------ orchestration

    async def _run_tasks(self) -> str:
        tasks: dict[asyncio.Task[str], str] = {
            asyncio.create_task(self._read_twilio(), name="twilio_reader"): "twilio_reader",
            asyncio.create_task(self._write_twilio(), name="twilio_writer"): "twilio_writer",
            asyncio.create_task(self._run_gemini(), name="gemini_supervisor"): "gemini_supervisor",
            asyncio.create_task(self._watch_turns(), name="turn_watchdog"): "turn_watchdog",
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
            await _cancel_all(tasks)

    async def _wait_for_stop(self) -> str:
        await self._stop_requested.wait()
        return self._stop_reason or "stopped"

    # ------------------------------------------------------------------ Gemini connection

    async def _run_gemini(self) -> str:
        """Connect to Gemini, and reconnect with the resumption handle when it goes away."""
        tools_enabled = self._tool_runner is not None
        instruction = build_system_instruction(
            demo_mode=self._settings.demo_mode,
            tools_enabled=tools_enabled,
            emergency_number=self._settings.emergency_number,
            channel=self.channel,
        )
        declarations = self._tools.executor.registry.gemini_tools() if self._tools and tools_enabled else None
        connected_once = False
        while True:
            config = build_live_config(
                self._settings,
                system_instruction=instruction,
                tools=declarations,
                resumption_handle=self._resume_handle,
            )
            connect_started = time.monotonic()
            try:
                async with self._live_factory(config) as live:
                    self._live = live
                    if not connected_once:
                        connected_once = True
                        self.metrics.gemini_connect_ms = round((time.monotonic() - connect_started) * 1000, 1)
                        await self._record(stage="conversation", stream_sid=self.stream_sid)
                        await live.send_text(OPENING_PROMPT)
                    else:
                        log.info("bridge.gemini_resumed", resumptions=self.metrics.resumptions)
                    outcome = await self._run_gemini_session(live)
            except GeminiLiveError as exc:
                if not connected_once:
                    log.error("bridge.gemini_unavailable", error=str(exc))
                    return "gemini_unavailable"
                log.warning("bridge.gemini_lost", error=str(exc))
                outcome = "gemini_closed"
            finally:
                self._live = None

            if self._resume_handle is None or self.metrics.resumptions >= MAX_RESUMPTIONS:
                if outcome == "go_away":
                    outcome = "gemini_closed"
                log.warning("bridge.gemini_not_resumable", outcome=outcome, has_handle=self._resume_handle is not None)
                return outcome
            self.metrics.resumptions += 1
            log.info("bridge.gemini_reconnecting", cause=outcome)
            await self._end_interrupted_turn()

    async def _run_gemini_session(self, live: LiveSession) -> str:
        self._reconnect_now.clear()
        self._reconnect_after_turn = False
        tasks: dict[asyncio.Task[str], str] = {
            asyncio.create_task(self._send_to_gemini(live), name="gemini_sender"): "gemini_sender",
            asyncio.create_task(self._receive_from_gemini(live), name="gemini_receiver"): "gemini_receiver",
            asyncio.create_task(self._wait_for_reconnect(), name="gemini_go_away"): "gemini_go_away",
        }
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            return done.pop().result()  # GeminiLiveError propagates to the supervisor
        finally:
            await _cancel_all(tasks)
            if self._go_away_timer is not None:
                self._go_away_timer.cancel()
                self._go_away_timer = None

    async def _wait_for_reconnect(self) -> str:
        await self._reconnect_now.wait()
        return "go_away"

    def _on_go_away(self, time_left: float | None) -> None:
        log.warning("bridge.gemini_go_away", time_left_s=time_left, resumable=self._resume_handle is not None)
        if self._resume_handle is None:
            return  # nothing to resume with; the session ends when Gemini closes it
        if not self._playback.generating and not self._caller_speaking:
            self._reconnect_now.set()  # nobody is talking: the best moment
            return
        # Reconnect right after the agent's turn: the caller is then still hearing the
        # ~1.2 s Gemini sends ahead of real time, which covers the reconnect. A timer makes
        # sure it happens before the server's deadline even if no turn ends.
        self._reconnect_after_turn = True
        delay = max(0.0, (time_left if time_left is not None else GO_AWAY_DEFAULT_S) - GO_AWAY_MARGIN_S)
        self._go_away_timer = asyncio.get_running_loop().call_later(delay, self._reconnect_now.set)

    async def _end_interrupted_turn(self) -> None:
        """A connection ended mid-turn: close the turn so playback tracking stays correct."""
        self._mute_rest_of_turn = False
        if self._playback.generating:
            await self._finish_agent_audio()
        self._turn_has_audio = False
        await self._flush_transcripts()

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
                    now = time.monotonic()
                    self._last_voice_at = now
                    self._silence.activity(now, caller=True)
                self._enqueue_inbound(pcm16k)
            elif event == "stop":
                return "caller_hangup"
            elif event == "mark":
                self._on_mark((message.get("mark") or {}).get("name"))
            elif event == "dtmf":
                digit = str((message.get("dtmf") or {}).get("digit", ""))[:1]
                log.info("bridge.dtmf", digit=digit)
                if digit:
                    self.caller_input.add_key(digit)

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

    def _on_mark(self, name: str | None) -> None:
        if self._playback.on_mark(name) and not self._playback.playing:
            # The caller has now heard everything the agent said.
            self._silence.activity(time.monotonic())
            log.debug("bridge.playback_done", mark=name)

    # ------------------------------------------------------------------ Gemini → Twilio

    async def _receive_from_gemini(self, live: LiveSession) -> str:
        async for event in live.events():
            if isinstance(event, AudioOut):
                await self._on_agent_audio(event.pcm)
            elif isinstance(event, SpeechStarted):
                await self._on_caller_speech_started()
            elif isinstance(event, SpeechEnded):
                self._caller_speaking = False
                self._silence.activity(time.monotonic(), caller=True)
            elif isinstance(event, Interrupted):
                await self._on_interrupted()
            elif isinstance(event, InputTranscript):
                self._caller_text.append(event.text)
                self.caller_input.add_speech(event.text)
                self._silence.activity(time.monotonic(), caller=True)
            elif isinstance(event, OutputTranscript):
                self._agent_text.append(event.text)
            elif isinstance(event, TurnComplete):
                await self._on_turn_complete()
            elif isinstance(event, ResumptionHandle):
                self._resume_handle = event.handle
            elif isinstance(event, GoAway):
                self._on_go_away(event.time_left_seconds)
            elif isinstance(event, ToolCallRequest):
                if self._tool_runner is not None:
                    self._tool_runner.submit(event.calls)
                else:
                    log.warning("bridge.unexpected_tool_call", names=[c.name for c in event.calls])
            elif isinstance(event, ToolCallCancelled):
                if self._tool_runner is not None:
                    self._tool_runner.cancel(event.ids)
        return "gemini_closed"

    async def _on_agent_audio(self, pcm24k: bytes) -> None:
        if self._mute_rest_of_turn:
            return  # the caller already barged in; Gemini's Interrupted is on its way
        now = time.monotonic()
        if not self._turn_has_audio:
            self._turn_has_audio = True
            if self.metrics.first_audio_ms is None:
                self.metrics.first_audio_ms = round((now - self.metrics.started_at) * 1000)
            elif self._last_voice_at is not None and now - self._last_voice_at < 10:
                latency = round((now - self._last_voice_at) * 1000)
                self.metrics.response_latencies_ms.append(latency)
                log.info("bridge.response_latency", latency_ms=latency)
        frames = self._outbound.convert(pcm24k)
        for payload in frames:
            await self._send_media(payload)
        mark = self._playback.on_frames(len(frames))
        if mark:
            await self._send_mark(mark)

    async def _send_media(self, payload: str) -> None:
        await self._queue({"event": "media", "streamSid": self.stream_sid, "media": {"payload": payload}})
        self.metrics.outbound_frames += 1

    async def _send_mark(self, name: str) -> None:
        await self._queue({"event": "mark", "streamSid": self.stream_sid, "mark": {"name": name}})

    async def _queue(self, message: dict[str, Any]) -> None:
        await self._outbound_q.put((self._playback.generation, message))

    async def _send_info(self, message: dict[str, Any]) -> None:
        """Browser calls only: live transcript and progress for the page (Twilio would reject unknown events)."""
        if self.channel == "web":
            await self._outbound_q.put((None, message))

    async def _on_tool_progress(self, tool: str, status: str, stage: str) -> None:
        await self._send_info({"event": "progress", "tool": tool, "status": status, "stage": stage})

    async def _finish_agent_audio(self) -> None:
        tail = self._outbound.flush()
        for payload in tail:
            await self._send_media(payload)
        mark = self._playback.on_turn_end(len(tail))
        if mark:
            await self._send_mark(mark)

    async def _on_turn_complete(self) -> None:
        if self._mute_rest_of_turn:
            self._mute_rest_of_turn = False
        else:
            await self._finish_agent_audio()
        self.metrics.turns += 1
        self._turn_has_audio = False
        await self._flush_transcripts()
        if self._ending is not None:
            self._ending_turn_done = True
        if self._reconnect_after_turn:
            self._reconnect_now.set()  # last: the receiver may be cancelled once this is set

    async def _on_caller_speech_started(self) -> None:
        self._caller_speaking = True
        self._silence.activity(time.monotonic(), caller=True)
        if self._ending is not None and self._ending_cancellable:
            log.info("bridge.ending_cancelled", reason=self._ending[0])
            self._ending = None
        if not self._playback.busy:
            return
        if self._playback.generating:
            # Gemini will send Interrupted for this; stop the audio now rather than ~100 ms later.
            self._mute_rest_of_turn = True
        else:
            # Gemini has finished, but the caller is still hearing buffered audio: only we can stop it.
            self.metrics.barge_ins_during_playback += 1
        await self._barge_in("caller_speech")

    async def _on_interrupted(self) -> None:
        if self._mute_rest_of_turn:
            self._mute_rest_of_turn = False  # already cleared at SpeechStarted
        else:
            await self._barge_in("gemini_interrupted")
        self._turn_has_audio = False
        # Not a moment to reconnect: the caller is speaking. Wait for the next TurnComplete.
        await self._flush_transcripts(agent_suffix=" [interrupted]")

    async def _barge_in(self, source: str) -> None:
        """Drop every queued agent frame and tell Twilio to stop playback now."""
        dropped = 0
        while not self._outbound_q.empty():
            self._outbound_q.get_nowait()
            dropped += 1
        self._outbound.reset()
        self._playback.barge_in()
        self._clear_requested_at = time.monotonic()
        await self._queue({"event": "clear", "streamSid": self.stream_sid})
        self.metrics.interruptions += 1
        log.info("bridge.interrupted", source=source, dropped_messages=dropped)

    async def _write_twilio(self) -> str:
        while True:
            generation, message = await self._outbound_q.get()
            if generation is not None and generation != self._playback.generation:
                self.metrics.stale_messages_dropped += 1
                continue
            try:
                await self._ws.send_text(json.dumps(message))
            except (WebSocketDisconnect, RuntimeError):
                return "websocket_closed"
            if message.get("event") == "clear" and self._clear_requested_at is not None:
                self.metrics.interruption_clear_ms.append((time.monotonic() - self._clear_requested_at) * 1000)
                self._clear_requested_at = None

    # ------------------------------------------------------------------ silence, wrap-up, ending

    async def _watch_turns(self) -> str:
        while True:
            await asyncio.sleep(WATCHDOG_INTERVAL_S)
            now = time.monotonic()
            if self._ending is not None:
                reason, give_up_at = self._ending
                if (self._ending_turn_done and not self._playback.playing) or now >= give_up_at:
                    return reason
                continue
            live = self._live
            if live is None:
                continue  # reconnecting
            agent_busy = self._playback.busy or (self._tool_runner is not None and self._tool_runner.busy)
            elapsed = now - self.metrics.started_at
            if (
                self._wrap_up_at is not None
                and not self._wrap_up_sent
                and elapsed >= self._wrap_up_at
                and (not agent_busy or elapsed >= self._wrap_up_at + WRAP_UP_GRACE_S)
            ):
                self._wrap_up_sent = True
                remaining = max(0, round(self._settings.max_call_duration_seconds - elapsed))
                log.info("bridge.wrap_up", remaining_s=remaining)
                await self._notify(live, WRAP_UP_NOTICE.format(seconds=remaining))
                continue
            action = self._silence.check(now, agent_busy=agent_busy or self._caller_speaking)
            if action == "prompt":
                self.metrics.silence_prompts += 1
                log.info("bridge.silence_prompt", count=self._silence.prompts_sent)
                await self._notify(live, SILENCE_PROMPT.format(seconds=self._settings.inactivity_prompt_seconds))
            elif action == "goodbye":
                log.info("bridge.silence_goodbye")
                self.end_after_current_turn("inactivity", cancellable=True)
                await self._notify(live, SILENCE_GOODBYE)

    # ------------------------------------------------------------------ tools

    async def _start_tools(self, tools: AgentTools) -> ToolRunner:
        try:
            state = await tools.state_store.load(self.call_sid, caller=self._caller, caller_key=self._caller_key)
        except Exception as exc:  # noqa: BLE001 - start with fresh state rather than fail the call
            log.warning("bridge.state_load_failed", error_type=type(exc).__name__)
            state = CallState(call_sid=self.call_sid, caller=self._caller, caller_key=self._caller_key)
        services, settings = tools.services, self._settings
        if self.channel == "web":
            # No phone number on a browser call: nothing can be texted and there is no call to transfer.
            services = dataclasses.replace(services, sms=None, links=None)
            settings = settings.model_copy(update={"enable_sms": False, "enable_human_handoff": False})
        ctx = ToolContext(
            settings=settings,
            state=state,
            services=services,
            caller_input=self.caller_input,
            request_end=lambda reason: self.end_after_current_turn(reason),
        )
        return ToolRunner(
            executor=tools.executor,
            ctx=ctx,
            send_responses=self._send_tool_responses,
            send_note=self._send_note,
            state_store=tools.state_store,
            calls=self._calls,
            on_progress=self._on_tool_progress if self.channel == "web" else None,
        )

    async def _stop_tools(self, runner: ToolRunner) -> None:
        # Let an in-flight action (a booking being written) finish and be recorded.
        try:
            await asyncio.wait_for(runner.wait_idle(), TOOL_DRAIN_S)
        except TimeoutError:
            log.warning("bridge.tools_still_running_at_end")
        await runner.aclose()

    async def _send_tool_responses(self, responses: list[types.FunctionResponse]) -> None:
        live = self._live
        if live is None:
            raise GeminiLiveError("no Gemini session (reconnecting)")
        await live.send_tool_responses(responses)

    async def _send_note(self, text: str) -> None:
        live = self._live
        if live is None:
            raise GeminiLiveError("no Gemini session (reconnecting)")
        await live.send_text(text)

    @property
    def workflow_state(self) -> CallState | None:
        return self._tool_runner.ctx.state if self._tool_runner else None

    async def _notify(self, live: LiveSession, text: str) -> None:
        try:
            await live.send_text(text)
        except GeminiLiveError as exc:
            # The supervisor sees the same failure and reconnects; nothing else to do here.
            log.warning("bridge.notify_failed", error=str(exc))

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
        await self._send_info({"event": "transcript", "role": role, "text": text})
        try:
            await self._calls.append_transcript(self.call_sid, role, text)
            events = self._tools.services.events if self._tools is not None else None
            if events is not None:
                await events.publish("call.transcript", call_sid=self.call_sid, role=role, text=text)
        except Exception as exc:  # noqa: BLE001 - storage problems must not break the call
            log.warning("bridge.transcript_store_failed", error_type=type(exc).__name__)

    async def _record(self, **fields: object) -> None:
        if self._calls is None:
            return
        try:
            await self._calls.set_fields(self.call_sid, **fields)
        except Exception as exc:  # noqa: BLE001 - storage problems must not break the call
            log.warning("bridge.record_failed", error_type=type(exc).__name__)


async def _cancel_all(tasks: dict[asyncio.Task[str], str]) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
