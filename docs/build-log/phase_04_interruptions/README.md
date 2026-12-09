# Phase 4 — Real-time interruptions and turn-taking

**Status: complete with simulated calls against the real Gemini API (2026-12-08). A real phone call is still to be confirmed.**

## 1. Objective
The conversation feels natural on a phone: the caller can talk over the agent at any time, silence is handled politely, calls end gracefully, and a Gemini reconnect does not drop the call.

## 2. Why this phase is necessary
In Phase 3, a barge-in only worked while Gemini was still generating. Audio already sent to Twilio kept playing. Silence, time limits and Gemini's periodic `GoAway` were not handled, so long or quiet calls ended abruptly.

## 3. Architecture
```text
                         ┌──────────── per call, lives as long as the call ─────────────┐
Twilio WS ─ reader ─► inbound queue ─► [ gemini_sender ] ─► Gemini Live  (connection #1, #2, …)
Twilio WS ◄ writer ◄─ outbound queue ◄ [ gemini_receiver ] ◄┘
              ▲ drops messages of an older generation
              │
          PlaybackTracker: marks every 1 s of agent audio + at turn end; Twilio echoes a mark once played
          SilenceMonitor:  silence counted from the end of *playback*
          turn watchdog:   check-in → goodbye → hang up · wrap-up before the time limit · end after goodbye played
          Gemini supervisor: GoAway/drop → reconnect with the latest resumption handle (≤ 3 per call)

Barge-in:
  Gemini voice_activity START  ─┬─ agent generating → clear now, mute rest of turn until Interrupted
                                └─ only playback pending (marks outstanding) → clear (Gemini cannot know)
  Gemini Interrupted (no earlier START) → clear
  clear: drain queue · reset resampler · generation += 1 · Twilio echoes pending marks
```

## 4. Dependencies
None new.

## 5. Files
| File | Purpose |
|---|---|
| `backend/app/voice/turn_taking.py` | `PlaybackTracker` (marks, generations) and `SilenceMonitor` (check-ins, goodbye), pure state |
| `backend/app/voice/call_bridge.py` | Gemini supervisor with resumption, barge-in rules, generation-tagged queue, turn watchdog |
| `backend/app/voice/gemini_live.py` | `SpeechStarted` and `SpeechEnded` events from `voice_activity`; optional VAD tuning; dropped connections become `GeminiLiveError` |
| `backend/app/config.py` | `GEMINI_VAD_*`, `CALL_WRAP_UP_SECONDS`, `INACTIVITY_*` |
| `docs/build-log/phase_04_interruptions/turn_sim.py` | Twilio simulator with a real-time playback clock, marks and an optional jitter buffer |
| `backend/tests/unit/test_turn_taking.py`, `tests/integration/test_turn_taking.py` | 27 new tests (plus Gemini unit tests) |

## 6. Configuration
| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_VAD_SILENCE_MS` | empty | Gemini's end-of-speech silence; empty = Gemini default |
| `GEMINI_VAD_END_SENSITIVITY` | empty | `high` or `low`; empty = default |
| `CALL_WRAP_UP_SECONDS` | `45` | The agent wraps up this long before `MAX_CALL_DURATION_SECONDS` |
| `INACTIVITY_PROMPT_SECONDS` | `12` | Silence before the agent checks in |
| `INACTIVITY_MAX_PROMPTS` | `2` | Check-ins before the goodbye |

## 7–10. Run
Same as Phase 3: `docker compose up -d --build`, the tunnel, then call the number.

## 11. Testing
```bash
cd backend && python -m pytest -q                                                # 138 tests
python docs/build-log/phase_04_interruptions/turn_sim.py playback_barge_in --jitter-buffer 1.0
python docs/build-log/phase_04_interruptions/turn_sim.py interrupt
python docs/build-log/phase_04_interruptions/turn_sim.py silence
```
Use `backend/.venv/Scripts/python` on Windows. The test audio comes from `docs/build-log/phase_03_audio_bridge/generate_test_audio.ps1`.

## 12. Expected output (actual runs)
```text
playback_barge_in --jitter-buffer 1.0
  Seconds of answer still to play when each mark arrived: 1.2, 1.2, 1.3, … (Gemini runs ~1.2 s ahead)
  Gemini finished generating; 1.0 s of the answer still queued for playback at barge-in
  clear after barge-in: 500 ms (discarded 0.5 s of audio)
  caller: Wait, stop. Actually, it is a flat tire, not the battery.
   agent: Got it, a flat tire. Thank you for clarifying. … do you happen to have a spare tire with you?
  PASS ×4   (barge_ins_during_playback=1, interruptions=1)

silence
  agent spoke 11.6 s / 27.1 s / 43.8 s into the silence; backend closed the stream after 49.1 s
   agent: Hello? Are you still there and can hear me?
   agent: Just checking in to make sure you can still hear me. Please let me know if you're safe.
   agent: Since I can't reach you, I'll disconnect now, but please call back if you need assistance.
  Call state: end_reason=inactivity      PASS ×3
```

## 13. Common errors
| Symptom | Cause and fix |
|---|---|
| Agent talks over the caller at pauses | `GEMINI_VAD_SILENCE_MS` set too low; clear it (default) or use 700+ |
| Agent keeps talking after the caller interrupts | Check for `bridge.interrupted` in the logs. If missing, the model may not send `voice_activity`; Gemini's `Interrupted` still works while it is generating |
| Calls hang up after a quiet period | Intended: `INACTIVITY_*`. Increase the values for callers who need more time |
| `bridge.gemini_not_resumable` | Gemini closed before sending a resumption handle; the caller hears the "lost connection" message |

## 14. Debugging
- `bridge.ended` metrics: `interruptions`, `barge_ins_during_playback`, `stale_messages_dropped`, `silence_prompts`, `resumptions`.
- `bridge.gemini_go_away`, `bridge.gemini_reconnecting`, `bridge.gemini_resumed` trace reconnects.
- `bridge.ending` / `bridge.ending_cancelled` trace goodbyes.

## 15. Acceptance criteria
- [x] Barge-in stops agent audio while Gemini generates (`clear` 453 ms after speech start, real Gemini)
- [x] Barge-in stops audio Gemini already finished but the caller is still hearing (marks; 500 ms, simulated 1 s phone buffer)
- [x] No stale audio after `clear` (generation tags, mute until `Interrupted`; tested)
- [x] Caller can change the request mid-answer; the agent follows (flat tyre)
- [x] Silence: check-ins, then a goodbye, then the call ends after the goodbye has played; speaking cancels it
- [x] Wrap-up notice before the time limit; the time-limit message still plays at the limit
- [x] Gemini `GoAway` and dropped connections resume with the handle without dropping the call (also seen with a real `GoAway`)
- [x] VAD tuning measured and configurable; defaults kept
- [ ] **On a real phone call**: needs you to call the number

## 16. Actual test results (2026-12-08)
- `pytest`: **138 passed** (27 new).
- Simulator: `playback_barge_in` 4/4, `interrupt` 3/3, `silence` 3/3, Phase 3 `conversation` 5/5 (median 1,833 ms).
- Real telephone call: **not yet performed**.

## 17. Remaining limitations
- How much audio the real phone path buffers beyond Gemini's 1.2 s lead is unmeasured; the barge-in-during-playback path is proven only in simulation.
- Barge-in detection depends on Gemini's voice activity detection (about 0.4–0.5 s after speech starts).
- If Gemini ever decides a sound was not an interruption after we cleared, the rest of that turn is muted (both use the same detector, so this should be rare).
- Response latency (~1.7–1.8 s) is mostly Gemini's end-of-speech wait.

## 18. Next phase
Phase 5: AI agent and tool execution. Function declarations, safe execution with timeouts, and a deterministic workflow: safety check, issue, location, vehicle, providers, booking with confirmation.
