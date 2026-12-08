"""Stateful streaming resampling for real-time audio.

Each direction of a call owns one :class:`StreamingResampler`. Its filter
state carries over between chunks, so 20 ms frames join without clicks.
Resampling each chunk on its own (stateless) would add an audible
discontinuity at every frame boundary.

Quality per direction was chosen by measurement (see PROGRESS.md):

* **Upsampling 8 → 16 kHz (caller → Gemini): ``QQ``.** Output is immediate
  (``LQ`` holds back about 60 ms) at 71.5 dB SNR against a very-high-quality
  reference. Upsampling cannot alias, so the cheaper filter loses nothing.
* **Downsampling 24 → 8 kHz (Gemini → caller): ``LQ``.** About 40 ms of delay,
  but frequencies above 4 kHz are suppressed by 81 dB. ``QQ`` does no
  anti-alias filtering: a 6 kHz component folds to an audible 2 kHz tone at
  full level.
"""

from __future__ import annotations

import numpy as np
import soxr


class StreamingResampler:
    def __init__(self, in_rate: int, out_rate: int, quality: str = "LQ") -> None:
        if in_rate <= 0 or out_rate <= 0:
            raise ValueError("sample rates must be positive")
        self.in_rate = in_rate
        self.out_rate = out_rate
        self._quality = quality
        self._stream = soxr.ResampleStream(in_rate, out_rate, 1, dtype="int16", quality=quality)

    def process(self, samples: np.ndarray) -> np.ndarray:
        """Resample one chunk. Output may be shorter early on while the filter fills."""
        if samples.size == 0:
            return np.zeros(0, dtype=np.int16)
        return self._stream.resample_chunk(np.ascontiguousarray(samples, dtype=np.int16))

    def flush(self) -> np.ndarray:
        """Return the samples still held in the filter and start a fresh stream.

        Call at the end of an utterance so its last few milliseconds are not lost.
        """
        tail = self._stream.resample_chunk(np.zeros(0, dtype=np.int16), last=True)
        self.reset()
        return tail

    def reset(self) -> None:
        """Discard all state, e.g. after an interruption, so stale audio cannot leak out."""
        self._stream = soxr.ResampleStream(self.in_rate, self.out_rate, 1, dtype="int16", quality=self._quality)

    @property
    def delay_ms(self) -> float:
        return float(self._stream.delay()) / self.out_rate * 1000
