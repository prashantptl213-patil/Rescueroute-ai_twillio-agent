"""Gemini Live API adapter (official ``google-genai`` SDK).

One :class:`GeminiLiveSession` corresponds to one phone call. It wraps the
SDK session and turns raw ``LiveServerMessage`` objects into small typed
events (:data:`LiveEvent`), so the audio bridge, tests and the local
microphone script all work with the same simple vocabulary.

Audio formats (Live API docs, checked 2026-12-08):
* input: raw 16-bit little-endian PCM, mono, 16 kHz (``audio/pcm;rate=16000``)
* output: raw 16-bit little-endian PCM, mono, 24 kHz
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from websockets.exceptions import ConnectionClosed

from app.config import Settings
from app.utils.logging import get_logger

log = get_logger("app.voice.gemini")
# API keys (AIza...) and key=/token= parameters that an error message might echo back.
_KEY_LIKE = re.compile(r"AIza[0-9A-Za-z_\-]*|\b(key|token|access_token)=\S+", re.IGNORECASE)

INPUT_SAMPLE_RATE = 16_000
OUTPUT_SAMPLE_RATE = 24_000
INPUT_MIME_TYPE = f"audio/pcm;rate={INPUT_SAMPLE_RATE}"


# --------------------------------------------------------------------------- events


@dataclass(frozen=True, slots=True)
class AudioOut:
    """A chunk of model speech: raw PCM16 mono at 24 kHz."""

    pcm: bytes


@dataclass(frozen=True, slots=True)
class InputTranscript:
    """Transcription of what the caller said (may arrive in pieces)."""

    text: str
    finished: bool = False


@dataclass(frozen=True, slots=True)
class OutputTranscript:
    """Transcription of what the model said (may arrive in pieces)."""

    text: str
    finished: bool = False


@dataclass(frozen=True, slots=True)
class Interrupted:
    """The caller started speaking; any queued model audio is now stale."""


@dataclass(frozen=True, slots=True)
class TurnComplete:
    """The model finished its turn."""


@dataclass(frozen=True, slots=True)
class SpeechStarted:
    """Gemini's voice activity detection heard the caller start speaking."""


@dataclass(frozen=True, slots=True)
class SpeechEnded:
    """Gemini's voice activity detection decided the caller stopped speaking."""


@dataclass(frozen=True, slots=True)
class ToolCallRequest:
    calls: tuple[types.FunctionCall, ...]


@dataclass(frozen=True, slots=True)
class ToolCallCancelled:
    ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GoAway:
    """The server will close the connection soon."""

    time_left_seconds: float | None


@dataclass(frozen=True, slots=True)
class ResumptionHandle:
    """A handle that can resume this session on a new connection."""

    handle: str


LiveEvent = (
    AudioOut
    | SpeechStarted
    | SpeechEnded
    | InputTranscript
    | OutputTranscript
    | Interrupted
    | TurnComplete
    | ToolCallRequest
    | ToolCallCancelled
    | GoAway
    | ResumptionHandle
)


class GeminiLiveError(RuntimeError):
    """A Live session could not be started or failed. The message is safe to log."""


# --------------------------------------------------------------------------- config


def build_live_config(
    settings: Settings,
    *,
    system_instruction: str,
    tools: Sequence[types.Tool] | None = None,
    resumption_handle: str | None = None,
) -> types.LiveConnectConfig:
    return types.LiveConnectConfig(
        # Native-audio Live models only support AUDIO output; text comes from transcription.
        response_modalities=[types.Modality.AUDIO],
        system_instruction=system_instruction,
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=settings.gemini_voice)
            )
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        # Without compression an audio session is capped at 15 minutes.
        context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
        # Ask for resumption handles so a dropped connection can be resumed (used from Phase 4/11).
        session_resumption=types.SessionResumptionConfig(handle=resumption_handle),
        realtime_input_config=_realtime_input_config(settings),
        tools=list(tools) if tools else None,
    )


def _realtime_input_config(settings: Settings) -> types.RealtimeInputConfig | None:
    """Voice activity detection tuning; ``None`` keeps Gemini's defaults.

    Measured 2026-12-08: a 500 ms silence threshold (with either end-of-speech
    sensitivity) made the agent talk at ordinary sentence pauses, so the
    default is left alone unless explicitly configured.
    """
    if settings.gemini_vad_silence_ms is None and settings.gemini_vad_end_sensitivity is None:
        return None
    end = {
        "high": types.EndSensitivity.END_SENSITIVITY_HIGH,
        "low": types.EndSensitivity.END_SENSITIVITY_LOW,
    }.get(settings.gemini_vad_end_sensitivity or "")
    return types.RealtimeInputConfig(
        automatic_activity_detection=types.AutomaticActivityDetection(
            silence_duration_ms=settings.gemini_vad_silence_ms, end_of_speech_sensitivity=end
        )
    )


def create_client(settings: Settings) -> genai.Client:
    if settings.google_api_key is None:
        raise GeminiLiveError("GOOGLE_API_KEY is not configured")
    return genai.Client(api_key=settings.google_api_key.get_secret_value(), http_options={"api_version": "v1beta"})


# --------------------------------------------------------------------------- translation


def translate(message: types.LiveServerMessage) -> list[LiveEvent]:
    """Convert one server message into zero or more events, in a stable order."""
    events: list[LiveEvent] = []
    # Sent by default on gemini-4-live (verified 2026-12-08); the earliest barge-in signal.
    activity = message.voice_activity
    if activity is not None and activity.voice_activity_type is not None:
        if activity.voice_activity_type == types.VoiceActivityType.ACTIVITY_START:
            events.append(SpeechStarted())
        elif activity.voice_activity_type == types.VoiceActivityType.ACTIVITY_END:
            events.append(SpeechEnded())
    content = message.server_content
    if content is not None:
        # Interruption first: everything queued before it must be discarded.
        if content.interrupted:
            events.append(Interrupted())
        if content.input_transcription and content.input_transcription.text:
            events.append(InputTranscript(content.input_transcription.text, bool(content.input_transcription.finished)))
        if content.model_turn and content.model_turn.parts:
            for part in content.model_turn.parts:
                blob = part.inline_data
                if blob and blob.data and (blob.mime_type or "audio/pcm").startswith("audio/"):
                    events.append(AudioOut(blob.data))
        if content.output_transcription and content.output_transcription.text:
            events.append(
                OutputTranscript(content.output_transcription.text, bool(content.output_transcription.finished))
            )
        if content.turn_complete:
            events.append(TurnComplete())
    if message.tool_call and message.tool_call.function_calls:
        events.append(ToolCallRequest(tuple(message.tool_call.function_calls)))
    if message.tool_call_cancellation and message.tool_call_cancellation.ids:
        events.append(ToolCallCancelled(tuple(message.tool_call_cancellation.ids)))
    if message.go_away is not None:
        left = message.go_away.time_left
        events.append(GoAway(_duration_seconds(left)))
    update = message.session_resumption_update
    if update is not None and update.resumable and update.new_handle:
        events.append(ResumptionHandle(update.new_handle))
    return events


def _duration_seconds(value: Any) -> float | None:
    """``time_left`` arrives as a protobuf-style duration string such as ``"9.5s"``."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    try:
        return float(text[:-1]) if text.endswith("s") else float(text)
    except ValueError:
        return None


# --------------------------------------------------------------------------- session


# A dropped or refused Live connection surfaces as one of these.
_CONNECTION_ERRORS = (ConnectionClosed, ConnectionError, genai_errors.APIError)


@asynccontextmanager
async def _connection_errors_as_live_error() -> AsyncIterator[None]:
    try:
        yield
    except _CONNECTION_ERRORS as exc:
        raise GeminiLiveError(f"Gemini Live connection lost: {type(exc).__name__}") from exc


class GeminiLiveSession:
    """One Live connection. Use as ``async with GeminiLiveSession(...) as live:``.

    ``send_*`` methods are safe to call from several tasks: a lock keeps
    frames from interleaving on the WebSocket.
    """

    def __init__(self, client: genai.Client, model: str, config: types.LiveConnectConfig) -> None:
        self._client = client
        self._model = model
        self._config = config
        self._connect_cm: AbstractAsyncContextManager[Any] | None = None
        self._session: Any = None
        self._send_lock = asyncio.Lock()
        self.connect_latency_ms: float | None = None

    async def __aenter__(self) -> GeminiLiveSession:
        started = time.perf_counter()
        self._connect_cm = self._client.aio.live.connect(model=self._model, config=self._config)
        try:
            self._session = await self._connect_cm.__aenter__()
        except genai_errors.APIError as exc:
            # Google's reason (quota, spending cap, unknown model...) is what an operator needs to act on.
            # Anything that looks like a key is removed first: it must never reach the logs.
            reason = _KEY_LIKE.sub("[redacted]", " ".join(str(exc.message or "").split()))[:160]
            raise GeminiLiveError(
                f"Gemini Live rejected the session: {exc.code} {exc.status} {reason}".rstrip()
            ) from exc
        except Exception as exc:
            raise GeminiLiveError(f"Could not connect to Gemini Live: {type(exc).__name__}") from exc
        self.connect_latency_ms = round((time.perf_counter() - started) * 1000, 1)
        log.info("gemini.connected", model=self._model, connect_ms=self.connect_latency_ms)
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if self._connect_cm is not None:
            try:
                await self._connect_cm.__aexit__(*exc_info)
            except Exception as exc:  # noqa: BLE001 - closing must not mask the original error
                log.warning("gemini.close_failed", error_type=type(exc).__name__)
            finally:
                self._connect_cm = None
                self._session = None
                log.info("gemini.closed")

    def _require_session(self) -> Any:
        if self._session is None:
            raise GeminiLiveError("Gemini Live session is not open")
        return self._session

    async def send_audio(self, pcm16k: bytes) -> None:
        """Send caller audio: raw PCM16 mono at 16 kHz, no WAV header."""
        session = self._require_session()
        async with self._send_lock, _connection_errors_as_live_error():
            await session.send_realtime_input(audio=types.Blob(data=pcm16k, mime_type=INPUT_MIME_TYPE))

    async def send_text(self, text: str) -> None:
        """Send a text input (used for the opening prompt and system notices)."""
        session = self._require_session()
        async with self._send_lock, _connection_errors_as_live_error():
            await session.send_realtime_input(text=text)

    async def end_audio_stream(self) -> None:
        """Tell the server the audio stream paused (flushes buffered audio)."""
        session = self._require_session()
        async with self._send_lock, _connection_errors_as_live_error():
            await session.send_realtime_input(audio_stream_end=True)

    async def send_tool_responses(self, responses: Sequence[types.FunctionResponse]) -> None:
        session = self._require_session()
        async with self._send_lock, _connection_errors_as_live_error():
            await session.send_tool_response(function_responses=list(responses))

    async def events(self) -> AsyncIterator[LiveEvent]:
        """Yield events for the life of the connection, across all turns.

        The SDK's ``receive()`` ends after each model turn, so it is called
        in a loop. A turn that yields nothing means the connection closed.
        """
        session = self._require_session()
        while True:
            received_any = False
            try:
                async for message in session.receive():
                    received_any = True
                    for event in translate(message):
                        yield event
            except _CONNECTION_ERRORS as exc:
                raise GeminiLiveError(f"Gemini Live connection lost: {type(exc).__name__}") from exc
            if not received_any:
                log.info("gemini.stream_ended")
                return
