"""Shared helpers for the Phase 2 scripts: path setup, WAV I/O, resampling."""

from __future__ import annotations

import sys
import wave
from pathlib import Path

import numpy as np

PHASE_DIR = Path(__file__).resolve().parent
BACKEND_DIR = PHASE_DIR.parent.parent / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import soxr  # noqa: E402

CHUNK_MS = 20  # Same frame size Twilio Media Streams use.


def read_wav_as_pcm16(path: Path, target_rate: int) -> bytes:
    """Read a WAV file and return mono PCM16 at ``target_rate`` (no header)."""
    with wave.open(str(path), "rb") as wav:
        if wav.getsampwidth() != 2:
            raise ValueError(f"{path.name}: expected 16-bit samples")
        rate, channels = wav.getframerate(), wav.getnchannels()
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1).astype(np.int16)
    if rate != target_rate:
        samples = soxr.resample(samples, rate, target_rate, quality="HQ").astype(np.int16)
    return samples.tobytes()


def write_wav(path: Path, pcm: bytes, rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm)


def chunks(pcm: bytes, rate: int, ms: int = CHUNK_MS) -> list[bytes]:
    size = rate * ms // 1000 * 2
    return [pcm[i : i + size] for i in range(0, len(pcm), size)]


def silence(rate: int, ms: int = CHUNK_MS) -> bytes:
    return bytes(rate * ms // 1000 * 2)
