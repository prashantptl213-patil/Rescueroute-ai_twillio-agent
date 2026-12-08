"""Turn-taking state for one call: what the caller is hearing, and when to act on silence.

Twilio plays agent audio from its own buffer, so "Gemini finished generating"
is not "the caller finished hearing it". ``PlaybackTracker`` closes that gap
with Twilio *marks*: a named mark is queued after the audio, and Twilio echoes
it back only once everything before it has been played. While any mark is
outstanding, agent audio is still playing on the phone.

Every barge-in starts a new *generation*. Outbound messages carry the
generation they belong to, and the writer drops anything older than the
current one, so audio already in flight can never play after a ``clear``.

``SilenceMonitor`` decides when nobody has spoken for too long: first a short
check-in, then, after the configured number of check-ins, a goodbye.

Both classes are plain synchronous state machines driven by the bridge; all
times come from the caller (``time.monotonic()``), which keeps them testable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

# One mark per second of agent audio, plus one at the end of every turn.
MARK_EVERY_FRAMES = 50


@dataclass
class PlaybackTracker:
    mark_every_frames: int = MARK_EVERY_FRAMES
    generation: int = 0
    generating: bool = False  # Gemini is producing audio for the current turn
    _pending: set[str] = field(default_factory=set)
    _seq: int = 0
    _frames_since_mark: int = 0

    @property
    def playing(self) -> bool:
        """Twilio still has agent audio buffered or playing."""
        return bool(self._pending)

    @property
    def busy(self) -> bool:
        """The agent is speaking, or about to (generation or playback in progress)."""
        return self.generating or self.playing

    def on_frames(self, count: int) -> str | None:
        """Agent frames were queued. Returns a mark name to queue after them, if due."""
        self.generating = True
        self._frames_since_mark += count
        if self._frames_since_mark >= self.mark_every_frames:
            return self._new_mark()
        return None

    def on_turn_end(self, final_frames: int = 0) -> str | None:
        """Gemini finished the turn; ``final_frames`` were just queued (the resampler tail).

        Returns the closing mark, if any audio is unmarked.
        """
        self.generating = False
        self._frames_since_mark += final_frames
        return self._new_mark() if self._frames_since_mark else None

    def on_mark(self, name: str | None) -> bool:
        """Twilio echoed a mark. Returns True if it was one we were waiting for."""
        if name in self._pending:
            self._pending.discard(name)
            return True
        return False  # an echo for audio that was cleared, or not ours

    def barge_in(self) -> int:
        """The caller interrupted: forget all outstanding audio and start a new generation."""
        self.generation += 1
        self.generating = False
        self._pending.clear()
        self._frames_since_mark = 0
        return self.generation

    def _new_mark(self) -> str:
        self._seq += 1
        self._frames_since_mark = 0
        name = f"g{self.generation}.{self._seq}"
        self._pending.add(name)
        return name


SilenceAction = Literal["prompt", "goodbye"]


@dataclass
class SilenceMonitor:
    prompt_after_s: float
    max_prompts: int
    last_activity: float
    prompts_sent: int = 0

    def activity(self, now: float, *, caller: bool = False) -> None:
        """Someone spoke. Caller speech also resets the check-in count."""
        self.last_activity = max(self.last_activity, now)
        if caller:
            self.prompts_sent = 0

    def check(self, now: float, *, agent_busy: bool) -> SilenceAction | None:
        """Call regularly. Returns what the agent should do about silence, if anything."""
        if agent_busy:
            # Silence is counted from when the agent stops talking.
            self.activity(now)
            return None
        if now - self.last_activity < self.prompt_after_s:
            return None
        self.last_activity = now
        if self.prompts_sent < self.max_prompts:
            self.prompts_sent += 1
            return "prompt"
        return "goodbye"
