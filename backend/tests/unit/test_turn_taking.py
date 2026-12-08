"""Phase 4: playback tracking, barge-in generations and the silence policy (pure state)."""

from __future__ import annotations

import pytest

from app.voice.turn_taking import MARK_EVERY_FRAMES, PlaybackTracker, SilenceMonitor

# --------------------------------------------------------------------------- PlaybackTracker


def test_marks_every_second_of_audio_and_at_turn_end() -> None:
    tracker = PlaybackTracker()
    marks = [tracker.on_frames(10) for _ in range(12)]  # 120 frames = 2.4 s
    assert [m for m in marks if m] == ["g0.1", "g0.2"]
    assert tracker.generating and tracker.busy
    assert tracker.on_turn_end() == "g0.3"  # the remaining 20 frames
    assert not tracker.generating
    assert tracker.playing and tracker.busy  # Twilio has not echoed the marks yet


def test_resampler_tail_at_turn_end_gets_a_mark() -> None:
    tracker = PlaybackTracker()
    assert tracker.on_frames(MARK_EVERY_FRAMES) == "g0.1"
    assert tracker.on_turn_end(final_frames=3) == "g0.2"


def test_turn_end_without_unmarked_audio_adds_no_mark() -> None:
    tracker = PlaybackTracker()
    assert tracker.on_frames(MARK_EVERY_FRAMES) == "g0.1"
    assert tracker.on_turn_end() is None


def test_playback_done_only_when_every_mark_is_echoed() -> None:
    tracker = PlaybackTracker()
    first = tracker.on_frames(MARK_EVERY_FRAMES)
    tracker.on_frames(5)
    last = tracker.on_turn_end()
    assert (first, last) == ("g0.1", "g0.2")
    assert tracker.on_mark(first)
    assert tracker.playing
    assert tracker.on_mark(last)
    assert not tracker.playing and not tracker.busy


def test_barge_in_starts_new_generation_and_forgets_pending_audio() -> None:
    tracker = PlaybackTracker()
    old = tracker.on_frames(MARK_EVERY_FRAMES)
    assert tracker.barge_in() == 1
    assert not tracker.busy
    # Twilio echoes cleared marks; they must not be mistaken for current audio.
    assert tracker.on_mark(old) is False
    assert tracker.on_mark(None) is False
    assert tracker.on_frames(MARK_EVERY_FRAMES) == "g1.2"


# --------------------------------------------------------------------------- SilenceMonitor


def test_silence_prompts_then_goodbye() -> None:
    monitor = SilenceMonitor(prompt_after_s=10, max_prompts=2, last_activity=0.0)
    assert monitor.check(9.9, agent_busy=False) is None
    assert monitor.check(10.0, agent_busy=False) == "prompt"
    assert monitor.check(15.0, agent_busy=False) is None  # the clock restarts after each prompt
    assert monitor.check(20.0, agent_busy=False) == "prompt"
    assert monitor.check(30.0, agent_busy=False) == "goodbye"


def test_silence_counts_from_when_the_agent_stops() -> None:
    monitor = SilenceMonitor(prompt_after_s=10, max_prompts=1, last_activity=0.0)
    assert monitor.check(25.0, agent_busy=True) is None  # agent talking for 25 s
    assert monitor.check(34.0, agent_busy=False) is None
    assert monitor.check(35.0, agent_busy=False) == "prompt"


def test_caller_speech_resets_check_ins_but_agent_activity_does_not() -> None:
    monitor = SilenceMonitor(prompt_after_s=10, max_prompts=1, last_activity=0.0)
    assert monitor.check(10.0, agent_busy=False) == "prompt"
    monitor.activity(12.0)  # agent finished its check-in
    assert monitor.prompts_sent == 1
    monitor.activity(13.0, caller=True)
    assert monitor.prompts_sent == 0
    assert monitor.check(23.0, agent_busy=False) == "prompt"


@pytest.mark.parametrize("earlier", [0.0, 5.0])
def test_activity_never_moves_the_clock_backwards(earlier: float) -> None:
    monitor = SilenceMonitor(prompt_after_s=10, max_prompts=1, last_activity=8.0)
    monitor.activity(earlier)
    assert monitor.last_activity == 8.0
