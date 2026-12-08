"""Per-call audio format conversion between Twilio and Gemini Live.

Inbound (caller → Gemini)::

    base64 → μ-law 8 kHz → PCM16 8 kHz → stateful resample → PCM16 16 kHz

Outbound (Gemini → caller)::

    PCM16 24 kHz → stateful resample → PCM16 8 kHz → μ-law → 20 ms frames → base64

Each converter belongs to exactly one call and one direction, because the
resampler state must never be shared between calls.
"""

from __future__ import annotations

import base64
import binascii
import time

import numpy as np

from app.voice.audio_codec import MULAW_SILENCE, mulaw_to_pcm16, pcm16_from_bytes, pcm16_to_mulaw
from app.voice.audio_resampler import StreamingResampler

TWILIO_SAMPLE_RATE = 8_000
GEMINI_INPUT_RATE = 16_000
GEMINI_OUTPUT_RATE = 24_000
FRAME_MS = 20
TWILIO_FRAME_BYTES = TWILIO_SAMPLE_RATE * FRAME_MS // 1000  # 160 μ-law bytes = 20 ms
# Twilio sends 20 ms frames; anything far larger is malformed or hostile.
MAX_INBOUND_PAYLOAD_BYTES = TWILIO_FRAME_BYTES * 50


class InvalidMediaError(ValueError):
    """A media payload could not be decoded."""


class InboundConverter:
    """Twilio μ-law frames → PCM16 16 kHz bytes for Gemini."""

    def __init__(self) -> None:
        self._resampler = StreamingResampler(TWILIO_SAMPLE_RATE, GEMINI_INPUT_RATE, quality="QQ")
        self.frames = 0
        self.total_convert_seconds = 0.0
        self.last_rms = 0.0

    def convert(self, payload_b64: str) -> bytes:
        started = time.perf_counter()
        try:
            mulaw = base64.b64decode(payload_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise InvalidMediaError("media payload is not valid base64") from exc
        if not mulaw or len(mulaw) > MAX_INBOUND_PAYLOAD_BYTES:
            raise InvalidMediaError(f"media payload size {len(mulaw)} out of range")
        pcm8k = mulaw_to_pcm16(mulaw)
        # Loudness of this frame (0..32767), used for latency measurement.
        self.last_rms = float(np.sqrt(np.mean(pcm8k.astype(np.float32) ** 2)))
        pcm16k = self._resampler.process(pcm8k)
        self.frames += 1
        self.total_convert_seconds += time.perf_counter() - started
        return pcm16k.tobytes()

    @property
    def average_convert_us(self) -> float:
        return self.total_convert_seconds / self.frames * 1e6 if self.frames else 0.0


class OutboundConverter:
    """Gemini PCM16 24 kHz chunks → base64 μ-law payloads of exactly 20 ms."""

    def __init__(self) -> None:
        self._resampler = StreamingResampler(GEMINI_OUTPUT_RATE, TWILIO_SAMPLE_RATE, quality="LQ")
        self._pending = bytearray()

    def convert(self, pcm24k: bytes) -> list[str]:
        """Convert a chunk; returns whole 20 ms frames and keeps the remainder."""
        samples = self._resampler.process(pcm16_from_bytes(pcm24k))
        self._pending += pcm16_to_mulaw(samples)
        return self._take_frames()

    def flush(self) -> list[str]:
        """End of the model's turn: emit the filter tail and pad the last frame with silence."""
        self._pending += pcm16_to_mulaw(self._resampler.flush())
        if self._pending:
            remainder = len(self._pending) % TWILIO_FRAME_BYTES
            if remainder:
                self._pending += bytes([MULAW_SILENCE]) * (TWILIO_FRAME_BYTES - remainder)
        return self._take_frames()

    def reset(self) -> None:
        """Drop buffered audio and filter state (after an interruption)."""
        self._pending.clear()
        self._resampler.reset()

    def _take_frames(self) -> list[str]:
        whole = len(self._pending) - len(self._pending) % TWILIO_FRAME_BYTES
        frames = [
            base64.b64encode(self._pending[i : i + TWILIO_FRAME_BYTES]).decode("ascii")
            for i in range(0, whole, TWILIO_FRAME_BYTES)
        ]
        del self._pending[:whole]
        return frames
