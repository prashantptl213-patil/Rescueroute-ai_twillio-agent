"""G.711 μ-law encoding and decoding with NumPy lookup tables.

Twilio Media Streams carry ``audio/x-mulaw`` at 8 kHz, mono, one byte per
sample. This module converts between that and signed 16-bit little-endian
PCM.

The tables implement the classic Sun Microsystems G.711 reference algorithm,
the same one CPython's ``audioop`` used. ``audioop`` is deprecated and was
removed in Python 3.13, so it is only used in tests to prove the tables
match it exactly for all 65,536 inputs.

Both directions are a single ``np.take`` over a lookup table, so converting a
20 ms frame costs microseconds and never blocks the event loop meaningfully.
"""

from __future__ import annotations

import numpy as np

_BIAS = 0x84
_CLIP = 8159  # magnitude limit in the 14-bit domain
_SEG_UEND = (0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF)

# μ-law silence: encoded value of PCM 0.
MULAW_SILENCE = 0xFF


def _encode_14bit(pcm_val: int) -> int:
    """Sun ``st_14linear2ulaw``: one 14-bit signed sample to a μ-law byte."""
    if pcm_val < 0:
        pcm_val = -pcm_val
        mask = 0x7F
    else:
        mask = 0xFF
    pcm_val = min(pcm_val, _CLIP) + (_BIAS >> 2)
    seg = next((i for i, end in enumerate(_SEG_UEND) if pcm_val <= end), 8)
    if seg >= 8:
        return 0x7F ^ mask
    return ((seg << 4) | ((pcm_val >> (seg + 1)) & 0x0F)) ^ mask


def _decode(u_val: int) -> int:
    """Sun ``st_ulaw2linear16``: one μ-law byte to a 16-bit signed sample."""
    u_val = ~u_val & 0xFF
    t = (((u_val & 0x0F) << 3) + _BIAS) << ((u_val & 0x70) >> 4)
    return (_BIAS - t) if (u_val & 0x80) else (t - _BIAS)


def _build_tables() -> tuple[np.ndarray, np.ndarray]:
    decode = np.array([_decode(u) for u in range(256)], dtype=np.int16)
    # Index the encode table by the int16 sample reinterpreted as uint16.
    samples = np.arange(65536, dtype=np.uint16).view(np.int16).astype(np.int32)
    encode = np.array([_encode_14bit(int(s) >> 2) for s in samples], dtype=np.uint8)
    return decode, encode


_DECODE_TABLE, _ENCODE_TABLE = _build_tables()


def mulaw_to_pcm16(data: bytes) -> np.ndarray:
    """Decode μ-law bytes into an int16 sample array."""
    if not data:
        return np.zeros(0, dtype=np.int16)
    return np.take(_DECODE_TABLE, np.frombuffer(data, dtype=np.uint8))


def pcm16_to_mulaw(samples: np.ndarray) -> bytes:
    """Encode int16 samples into μ-law bytes."""
    if samples.size == 0:
        return b""
    if samples.dtype != np.int16:
        raise TypeError(f"expected int16 samples, got {samples.dtype}")
    return np.take(_ENCODE_TABLE, samples.view(np.uint16)).tobytes()


def pcm16_from_bytes(data: bytes) -> np.ndarray:
    """Interpret raw little-endian PCM16 bytes (e.g. from Gemini) as samples."""
    if len(data) % 2:
        raise ValueError("PCM16 data must have an even number of bytes")
    return np.frombuffer(data, dtype="<i2").astype(np.int16, copy=False)
