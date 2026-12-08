"""Server-side evidence that the *caller* (not the model) agreed to something.

The model could call ``confirm_booking`` without asking. So the backend checks
what the caller actually said (Gemini's input transcription) or pressed
(DTMF) *after* the quote was created. Anything hesitant or negative is not a
yes: asking again is cheap, a wrong booking is not.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

_AFFIRMATIVE = re.compile(
    r"\b(yes|yeah|yep|yup|sure|correct|confirm(ed)?|go ahead|book it|do it|please do|that'?s right|"
    r"sounds good|okay|ok|absolutely|definitely|alright|all right)\b",
    re.IGNORECASE,
)
_NEGATIVE = re.compile(
    r"\b(no|nope|nah|don'?t|do not|not yet|wait|cancel|stop|hold on|never ?mind|not sure|maybe|too (much|expensive))\b",
    re.IGNORECASE,
)
_CANCEL = re.compile(r"\b(cancel|call (it|that) off|don'?t need (it|them|the|a))\b", re.IGNORECASE)


def is_affirmative(text: str) -> bool:
    return bool(_AFFIRMATIVE.search(text)) and not _NEGATIVE.search(text)


def asks_to_cancel(text: str) -> bool:
    return bool(_CANCEL.search(text))


@dataclass
class CallerInputLog:
    """What the caller said (transcription chunks) and pressed, with wall-clock times."""

    speech: list[tuple[float, str]] = field(default_factory=list)
    keys: list[tuple[float, str]] = field(default_factory=list)

    def add_speech(self, text: str, at: float | None = None) -> None:
        self.speech.append((at if at is not None else time.time(), text))
        del self.speech[:-200]

    def add_key(self, digit: str, at: float | None = None) -> None:
        self.keys.append((at if at is not None else time.time(), digit))
        del self.keys[:-50]

    def speech_since(self, since: float) -> str:
        return "".join(text for at, text in self.speech if at >= since).strip()

    def keys_since(self, since: float) -> list[str]:
        return [digit for at, digit in self.keys if at >= since]
