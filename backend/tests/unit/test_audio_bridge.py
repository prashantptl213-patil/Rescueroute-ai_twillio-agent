"""Phase 3: μ-law codec, stateful resampling and per-call audio conversion."""

from __future__ import annotations

import base64
import warnings

import numpy as np
import pytest

from app.voice.audio_bridge import (
    TWILIO_FRAME_BYTES,
    InboundConverter,
    InvalidMediaError,
    OutboundConverter,
)
from app.voice.audio_codec import MULAW_SILENCE, mulaw_to_pcm16, pcm16_from_bytes, pcm16_to_mulaw
from app.voice.audio_resampler import StreamingResampler
from app.voice.call_bridge import StreamStart

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    try:
        import audioop  # removed in Python 3.13; used only as a reference implementation
    except ImportError:  # pragma: no cover
        audioop = None

ALL_PCM = np.arange(-32768, 32768, dtype=np.int16)


def sine(freq: float, rate: int, seconds: float, amplitude: int = 8000) -> np.ndarray:
    t = np.arange(int(rate * seconds)) / rate
    return (amplitude * np.sin(2 * np.pi * freq * t)).astype(np.int16)


# --------------------------------------------------------------------------- codec


@pytest.mark.skipif(audioop is None, reason="audioop not available on this Python")
def test_encode_matches_audioop_for_every_sample() -> None:
    assert pcm16_to_mulaw(ALL_PCM) == audioop.lin2ulaw(ALL_PCM.tobytes(), 2)


@pytest.mark.skipif(audioop is None, reason="audioop not available on this Python")
def test_decode_matches_audioop_for_every_byte() -> None:
    every_byte = bytes(range(256))
    assert mulaw_to_pcm16(every_byte).tobytes() == audioop.ulaw2lin(every_byte, 2)


def test_roundtrip_error_is_within_g711_quantisation() -> None:
    decoded = mulaw_to_pcm16(pcm16_to_mulaw(ALL_PCM)).astype(np.int32)
    error = np.abs(decoded - ALL_PCM.astype(np.int32))
    # μ-law step size grows with amplitude: at most ~1/16 of the value, plus a small floor.
    assert np.all(error <= np.abs(ALL_PCM.astype(np.int32)) // 16 + 132)


def test_silence_and_empty_input() -> None:
    assert pcm16_to_mulaw(np.zeros(4, dtype=np.int16)) == bytes([MULAW_SILENCE]) * 4
    assert mulaw_to_pcm16(b"").size == 0
    assert pcm16_to_mulaw(np.zeros(0, dtype=np.int16)) == b""


def test_encode_rejects_wrong_dtype() -> None:
    with pytest.raises(TypeError):
        pcm16_to_mulaw(np.zeros(4, dtype=np.float32))


def test_pcm16_from_bytes_requires_even_length() -> None:
    with pytest.raises(ValueError, match="even"):
        pcm16_from_bytes(b"\x00\x01\x02")


# --------------------------------------------------------------------------- resampler


@pytest.mark.parametrize(
    ("in_rate", "out_rate", "frame", "quality"), [(8000, 16000, 160, "QQ"), (24000, 8000, 480, "LQ")]
)
def test_streaming_matches_whole_signal_resampling(in_rate: int, out_rate: int, frame: int, quality: str) -> None:
    """Chunked, stateful output must equal resampling the whole signal at once (no seams)."""
    signal = sine(440, in_rate, 1.0)
    chunked = StreamingResampler(in_rate, out_rate, quality)
    pieces = [chunked.process(signal[i : i + frame]) for i in range(0, signal.size, frame)]
    pieces.append(chunked.flush())
    streamed = np.concatenate(pieces)

    whole = StreamingResampler(in_rate, out_rate, quality)
    reference = np.concatenate([whole.process(signal), whole.flush()])
    assert streamed.size == reference.size
    # Integer rounding differs by a unit or two; a seam between chunks would be hundreds.
    assert np.max(np.abs(streamed.astype(np.int32) - reference.astype(np.int32))) <= 4


def test_resampled_length_is_correct() -> None:
    r = StreamingResampler(8000, 16000)
    total = sum(r.process(np.zeros(160, dtype=np.int16)).size for _ in range(50)) + r.flush().size
    assert total == 16000  # 1 s in, 1 s out


def _first_output_ms(resampler: StreamingResampler, frame: int) -> int:
    for i in range(20):
        if resampler.process(np.zeros(frame, dtype=np.int16)).size:
            return i * 20
    return 10_000


def test_bridge_resamplers_are_low_latency() -> None:
    assert _first_output_ms(InboundConverter()._resampler, 160) == 0
    assert _first_output_ms(OutboundConverter()._resampler, 480) <= 40


def test_outbound_filter_suppresses_aliasing() -> None:
    """A 6 kHz component cannot exist at 8 kHz; it must be filtered, not folded to 2 kHz."""
    resampler = OutboundConverter()._resampler
    tone = sine(6000, 24000, 1.0)
    out = np.concatenate([resampler.process(tone[i : i + 480]) for i in range(0, tone.size, 480)])[1000:]
    level_db = 20 * np.log10(np.sqrt(np.mean(out.astype(float) ** 2)) / (8000 / np.sqrt(2)) + 1e-12)
    assert level_db < -60


def test_reset_discards_state() -> None:
    r = StreamingResampler(24000, 8000)
    r.process(sine(300, 24000, 0.1))
    r.reset()
    assert r.flush().size == 0


# --------------------------------------------------------------------------- converters


def _b64_mulaw(samples: np.ndarray) -> str:
    return base64.b64encode(pcm16_to_mulaw(samples)).decode()


def test_inbound_converts_20ms_frames_to_16k_pcm() -> None:
    conv = InboundConverter()
    total = sum(len(conv.convert(_b64_mulaw(np.zeros(160, dtype=np.int16)))) for _ in range(50))
    # 1 s of 16 kHz PCM16 is 32000 bytes; the inbound resampler holds back only a few samples.
    assert 31900 <= total <= 32000
    assert conv.frames == 50
    assert conv.average_convert_us > 0


def test_inbound_measures_loudness() -> None:
    conv = InboundConverter()
    conv.convert(_b64_mulaw(np.zeros(160, dtype=np.int16)))
    assert conv.last_rms < 10
    conv.convert(_b64_mulaw(sine(300, 8000, 0.02, amplitude=10000)))
    assert conv.last_rms > 5000


@pytest.mark.parametrize("payload", ["not base64!!", "", base64.b64encode(b"x" * 100_000).decode()])
def test_inbound_rejects_bad_payloads(payload: str) -> None:
    with pytest.raises(InvalidMediaError):
        InboundConverter().convert(payload)


def test_outbound_emits_exact_20ms_frames_and_pads_on_flush() -> None:
    conv = OutboundConverter()
    speech = sine(300, 24000, 0.51)
    frames = []
    for i in range(0, speech.size, 1234):  # odd chunk sizes, like Gemini's
        frames += conv.convert(speech[i : i + 1234].tobytes())
    frames += conv.flush()
    decoded = [base64.b64decode(f) for f in frames]
    assert all(len(f) == TWILIO_FRAME_BYTES for f in decoded)
    assert len(decoded) == 26  # 0.51 s = 25.5 frames -> 26, the last padded
    assert decoded[-1].endswith(bytes([MULAW_SILENCE]))


def test_outbound_reset_drops_partial_audio() -> None:
    conv = OutboundConverter()
    conv.convert(sine(300, 24000, 0.015).tobytes())  # less than one output frame
    conv.reset()
    assert conv.flush() == []


# --------------------------------------------------------------------------- start message


def _start(**start_overrides) -> dict:
    start = {
        "streamSid": "MZ" + "1" * 32,
        "callSid": "CA" + "2" * 32,
        "accountSid": "AC" + "3" * 32,
        "tracks": ["inbound"],
        "mediaFormat": {"encoding": "audio/x-mulaw", "sampleRate": 8000, "channels": 1},
        "customParameters": {"token": "abc"},
    }
    start.update(start_overrides)
    return {"event": "start", "sequenceNumber": "1", "start": start, "streamSid": start["streamSid"]}


def test_stream_start_parses_twilio_message() -> None:
    parsed = StreamStart.from_message(_start())
    assert parsed.call_sid.startswith("CA")
    assert parsed.custom_parameters == {"token": "abc"}


@pytest.mark.parametrize(
    "overrides",
    [{"callSid": None}, {"mediaFormat": {"encoding": "audio/l16", "sampleRate": 16000, "channels": 1}}],
)
def test_stream_start_rejects_bad_messages(overrides) -> None:
    with pytest.raises(ValueError):
        StreamStart.from_message(_start(**overrides))
