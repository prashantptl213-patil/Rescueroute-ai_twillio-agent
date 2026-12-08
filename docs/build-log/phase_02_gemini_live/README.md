# Phase 2 — Standalone Gemini Live API

**Status: complete (verified 2026-12-08 against the real API).**

## 1. Objective
Prove Gemini Live understands speech and answers with natural speech over several turns, using only the official `google-genai` SDK and no Twilio.

## 2. Why this phase is necessary
If calls sound wrong in Phase 3, the cause could be Twilio, the audio conversion, or Gemini. Verifying Gemini on its own first, with clean 16 kHz input, removes one of those suspects and gives a baseline for latency and quality.

## 3. Architecture
```text
Microphone (device rate, e.g. 44.1 kHz) ─ soxr LQ → PCM16 16 kHz, 20 ms frames ─ bounded queue (drop oldest) ─┐
                                                                                                                 ▼
                                                     GeminiLiveSession (app/voice/gemini_live.py)  ⇄  gemini-4-live
                                                                                                                 │
Speaker ◄─ PortAudio callback ◄─ playback buffer (cleared on Interrupted) ◄─ soxr LQ ◄─ PCM16 24 kHz AudioOut ◄──┘
```
`GeminiLiveSession` is the same adapter Phase 3 uses for phone calls. It turns raw SDK messages into typed events: `AudioOut`, `InputTranscript`, `OutputTranscript`, `Interrupted`, `TurnComplete`, `ToolCallRequest`, `ToolCallCancelled`, `GoAway`, `ResumptionHandle`.

## 4. Dependencies
`google-genai==3.8.0`, `soxr==1.2.0`, `numpy`. For the microphone script only: `sounddevice==0.5.6` ([requirements.txt](requirements.txt)).

## 5. Files
| File | Purpose |
|---|---|
| `backend/app/voice/gemini_live.py` | Live config builder, client factory, message → event translation, session wrapper with serialised sends |
| `backend/app/agent/instructions.py` | System instruction built from sections (identity, workflow, safety, tool rules or "no tools yet", interruptions, demo mode) |
| `backend/tests/unit/test_gemini_live.py` | 14 tests with a fake SDK client |
| `docs/build-log/phase_02_gemini_live/live_check.py` | Automated check against the real API using spoken WAV prompts |
| `docs/build-log/phase_02_gemini_live/mic_test.py` | Interactive microphone and speaker conversation |
| `docs/build-log/phase_02_gemini_live/generate_test_audio.ps1` | Makes the spoken prompts with Windows' built-in speech synthesizer |

## 6. Configuration
`GOOGLE_API_KEY`, `GEMINI_LIVE_MODEL` (default `gemini-4-live`), `GEMINI_VOICE` (default `Kore`), `DEMO_MODE`.

Session settings: AUDIO response modality; prebuilt voice; input and output transcription; sliding-window context compression (lifts the 15-minute audio session limit); session resumption handles requested; Gemini's automatic voice activity detection with default sensitivity.

## 7–10. Install and run
```bash
backend/.venv/Scripts/python -m pip install -r docs/build-log/phase_02_gemini_live/requirements.txt

# Automated, no microphone:
powershell.exe -NoProfile -File docs/build-log/phase_02_gemini_live/generate_test_audio.ps1
backend/.venv/Scripts/python docs/build-log/phase_02_gemini_live/live_check.py

# Interactive (use headphones):
backend/.venv/Scripts/python docs/build-log/phase_02_gemini_live/mic_test.py --check-devices
backend/.venv/Scripts/python docs/build-log/phase_02_gemini_live/mic_test.py
```
On Linux/macOS use `backend/.venv/bin/python`. `generate_test_audio.ps1` is Windows-only; on other systems record your own 16-bit WAVs into `test_audio/`.

## 11. Testing
```bash
cd backend && python -m pytest -q tests/unit/test_gemini_live.py
```

## 12. Expected output
```text
Connected to gemini-4-live in 1694.9 ms

[00_greeting] audio 12.9 s, first audio after 473 ms
  agent:  Hello, thanks for calling RescueRoute. I'm your AI roadside assistance agent. Please note this is a
          hackathon demonstration line. First, I want to make sure you're safe. Are you in any immediate danger…?

[01_battery] audio 10.3 s, first audio after 248 ms
  caller: Hi. My car battery is dead and I am stuck in a supermarket parking lot. I am safe.
  agent:  I'm glad to hear you're safe. A dead battery can be frustrating… could you please tell me the make,
          model, and colour of your vehicle?

[02_context] audio 13.4 s, first audio after 342 ms
  caller: Sorry. Can you remind me what I said was wrong with my car?
  agent:  Of course. You mentioned that your car battery is dead. Since I am an AI assistant on a demonstration
          line, I can't dispatch real help…

PASS  greeting returned audio
PASS  spoken input understood (transcript mentions battery)
PASS  spoken reply generated
PASS  context kept across turns (reply mentions battery)
```

## 13. Common errors
| Symptom | Cause and fix |
|---|---|
| `Gemini Live rejected the session: 403 PERMISSION_DENIED` | Invalid API key, or the Live API is not enabled for the key's project. |
| `… 404 NOT_FOUND` | `GEMINI_LIVE_MODEL` is wrong or retired. Check https://aistudio.google.com/docs/models. |
| `… 429 RESOURCE_EXHAUSTED` | Quota or rate limit reached; wait, or check AI Studio usage. |
| Agent keeps stopping mid-sentence | The microphone is hearing the speakers. Use headphones or `--half-duplex`. |
| `Audio device error` | Run `--check-devices`; choose another default device in the OS sound settings. |
| `System.Speech` not found | Run the `.ps1` with `powershell.exe` (Windows PowerShell 5), not `pwsh`. |

## 14. Debugging
- `live_check.py` saves each agent reply in `output/*.wav`; listen to them to judge voice quality.
- Set `LOG_LEVEL=DEBUG` and change `configure_logging("WARNING")` in the scripts to see `gemini.connected` and `gemini.closed`.
- Each event type is a plain dataclass, so printing events is a quick way to trace a session.

## 15. Acceptance criteria
- [x] Gemini understands microphone-style input (16 kHz PCM streamed in real time): transcription correct
- [x] Gemini generates audible responses (10–13 s of 24 kHz speech per turn, saved and played)
- [x] Multiple conversational turns work with context kept
- [x] No separate speech-to-text or text-to-speech service is used: Gemini's native audio in and out only
- [x] API errors are handled: connection and API errors become `GeminiLiveError` with no secrets in the message (unit-tested)
- [x] Model is configurable and checked against current docs (`gemini-4-live`)

## 16. Actual test results (2026-12-08)
- `pytest`: **73 passed** (14 new for Phase 2), 0 failed, 0 skipped.
- `live_check.py` (real API, synthesized speech): **4 of 4 passed**. Connect time 1.7 s; first agent audio 248–473 ms after the input ended.
- `mic_test.py --seconds 20` (real microphone and headphones): connected in 1.0 s; 979 microphone frames sent (20 ms each); 11.1 s of greeting received and played; transcript printed. **A two-way spoken conversation with a human has not yet been verified.** Please run `mic_test.py` and talk to it.

## 17. Remaining limitations
- The synthesized test voice is clean and robotic; accents and background noise are covered in Phase 12.
- Session resumption handles are received but not yet used to reconnect (Phase 4/11).
- Gemini's voice activity detection uses default settings; tuning for phone audio is in Phase 4.

## 18. Next phase
Phase 3: the Twilio Media Streams bridge. Telephone μ-law 8 kHz audio goes to 16 kHz PCM for Gemini, and Gemini's 24 kHz output goes back to μ-law 8 kHz, using this same `GeminiLiveSession`.
