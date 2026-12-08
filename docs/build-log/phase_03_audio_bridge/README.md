# Phase 3 — Twilio bidirectional audio bridge

**Status: complete with simulated calls against the real Gemini API (2026-12-08). A real phone call is still to be confirmed.**

## 1. Objective
A caller dials the Twilio number and has a natural, multi-turn spoken conversation with Gemini Live.

## 2. Why this phase is necessary
It joins the two halves proven in Phases 1 and 2. Everything after this (tools, bookings, dashboard) depends on a reliable, low-latency, correctly converted audio path.

## 3. Architecture
```text
                 POST /voice/incoming (signed)
Twilio ────────────────────────────────────────► FastAPI ── issue single-use stream token (Redis, 120 s)
       ◄──── <Connect><Stream url="wss://…/ws/media"><Parameter name="token"/></Stream></Connect><Hangup/>

Twilio ══ WSS /ws/media ══► signature check (wss/https, ± trailing slash) → start → account + token check
                            → CallSessionRegistry (MAX_CONCURRENT_CALLS) → CallBridge (one per call)

CallBridge (4 tasks + stop watch, all state per call):
  twilio_reader:  media → base64 → μ-law 8k → PCM16 8k → soxr QQ → PCM16 16k → inbound queue (100 frames, drop oldest)
  gemini_sender:  inbound queue → batches ≤100 ms → GeminiLiveSession.send_audio
  gemini_receiver: AudioOut 24k → soxr LQ → 8k → μ-law → exact 20 ms frames → outbound queue (1000, backpressure)
                   Interrupted → drain queue, reset converter, send "clear"; TurnComplete → flush tail, store transcript
  twilio_writer:  outbound queue → WebSocket (the only sender)
Exit: caller hang-up | socket closed | Gemini closed | max duration | server shutdown
      → if the caller is still on the line: REST redirect to an apology / time-limit TwiML
```

## 4. Dependencies
No new packages (`numpy`, `soxr`, `twilio`, `google-genai`, `websockets` are already pinned).

## 5. Files
| File | Purpose |
|---|---|
| `backend/app/voice/audio_codec.py` | G.711 μ-law via NumPy lookup tables, identical to `audioop` for all 65,536 inputs |
| `backend/app/voice/audio_resampler.py` | Stateful streaming resampler (`soxr`); quality chosen per direction by measurement |
| `backend/app/voice/audio_bridge.py` | Per-call inbound and outbound converters; 20 ms framing; payload validation |
| `backend/app/voice/call_bridge.py` | The real-time bridge: tasks, queues, backpressure, interruption, transcripts, metrics |
| `backend/app/voice/twilio_stream.py` | `/ws/media` endpoint: admission checks, registry, exit messages |
| `backend/app/voice/session_manager.py` | Active-call registry, concurrency limit, graceful shutdown |
| `backend/app/voice/call_control.py` | Twilio REST redirect so a caller always hears why a call ends |
| `backend/app/voice/twiml.py` | All TwiML documents in one place |
| `backend/app/voice/call_lifecycle.py` | + stream tokens, extra call fields, transcripts in Redis |
| `docs/build-log/phase_03_audio_bridge/stream_sim.py` | Twilio simulator: a full call against the real backend and Gemini, no phone |
| `backend/tests/unit/test_audio_bridge.py`, `tests/integration/test_media_stream.py`, `tests/fakes.py` | 37 new tests |

## 6. Configuration
| Variable | Default | Meaning |
|---|---|---|
| `VOICE_PIPELINE` | `media_stream` | `greeting` returns to the Phase 1 connectivity test |
| `MAX_CONCURRENT_CALLS` | `10` | Per backend process; further calls hear "all lines are busy" |
| `MAX_CALL_DURATION_SECONDS` | `600` | Then the caller hears a time-limit message |

## 7–10. Run
```bash
docker compose up -d --build
ngrok http 8000 --url=https://<your-static-domain>
cd backend && python -m scripts.twilio_number      # webhooks must point at the tunnel
```
Then call the number.

## 11. Testing
```bash
cd backend && python -m pytest -q                                            # 111 tests
powershell.exe -NoProfile -File docs/build-log/phase_03_audio_bridge/generate_test_audio.ps1   # 8 kHz spoken prompts
backend/.venv/Scripts/python docs/build-log/phase_03_audio_bridge/stream_sim.py conversation  # real Gemini, no phone
```
On Linux/macOS, record your own 8 kHz 16-bit mono WAVs with the same names into `test_audio/`.

## 12. Expected output (actual run)
```text
greeting: first audio 1750 ms after stream start
01_battery.wav: first agent audio 1734 ms after the caller's speech ended
02_context.wav: first agent audio 1672 ms after the caller's speech ended

Transcript stored by the backend:
   agent: Hello, thanks for calling RescueRoute. Please note this is a demo line for a hackathon demonstration. …
  caller: Hi. My car battery is dead and I am stuck in a supermarket parking lot. I am safe.
   agent: I'm glad to hear you're safe. A dead battery can be frustrating … make, model, and colour of your vehicle?
  caller: Sorry. Can you remind me what I said was wrong with my car?
   agent: Of course. You mentioned that your car battery is dead. …

Bridge metrics: agent_turns=3, inbound_dropped=0, inbound_convert_avg_us=171.2, response_latency_median_ms=1692, response_latency_p95_ms=1714
PASS  greeting received / reply to 01 / reply to 02 / caller speech understood / context kept
```

## 13. Common errors
| Symptom | Cause and fix |
|---|---|
| Call connects, then silence, then hang-up | Check `docker compose logs backend` for `stream.signature_invalid` (`PUBLIC_BASE_URL` mismatch) or `stream.token_invalid` (token expired or reused). |
| Caller hears "technical problem" | `bridge.gemini_unavailable`: check the API key, the model ID, and quota. |
| Caller hears "lost the connection" | Gemini closed the session mid-call; see `bridge.ended reason=…`. |
| Robotic or garbled audio | A codec or sample-rate mismatch; the unit tests compare against `audioop` and check for aliasing. |
| Slow first response | The Gemini connect time (about 1–2 s) is included in `first_audio_ms`. |

## 14. Debugging
- `bridge.ended` logs a summary per call: reason, frames, drops, latency median and p95, conversion time.
- `redis-cli HGETALL rr:call:<CallSid>` and `LRANGE rr:call:<CallSid>:transcript 0 -1` show the stored state and transcript.
- The simulator saves the agent's 8 kHz audio in `docs/build-log/phase_03_audio_bridge/output/` for listening.

## 15. Acceptance criteria
- [x] `/ws/media` endpoint; TwiML uses `<Connect><Stream url="wss://…/ws/media">`
- [x] Handles connected, start, media, mark, dtmf, stop
- [x] Two concurrent pipelines (four tasks), bounded queues, backpressure (inbound drop-oldest, outbound blocking)
- [x] Resampling state preserved across chunks (chunked output equals whole-signal output within ±4 of 32,767)
- [x] Raw audio without WAV headers; payloads validated (base64, size, media format)
- [x] No blocking of the event loop (conversion about 15 µs per frame in isolation, 171 µs average inside the live server)
- [x] One Gemini session per call, opened once and reused for every turn
- [x] Disconnections handled; all tasks cancelled and awaited at call end
- [x] Latency tracked (end of caller speech → first agent audio; stream start → greeting)
- [x] Multi-turn conversation over the Twilio protocol with real Gemini (simulator)
- [ ] **Natural multi-turn conversation on a real phone call**: needs you to call the number

## 16. Actual test results (2026-12-08)
- `pytest`: **111 passed**, 0 failed (37 new: codec equal to `audioop` for every input, resampler continuity, latency and anti-aliasing, converters, admission, token reuse, concurrency limit, Gemini failure paths, malformed input, clear on interruption).
- Simulator `conversation` (real `gemini-4-live`): **5 of 5 passed**; median response latency **1,692 ms**, p95 1,714 ms (target: median under 2 s, p95 under 3 s); 0 frames dropped.
- Simulator `interrupt`: `clear` sent 454 ms after the barge-in started; the agent switched from battery to flat tyre.
- Real telephone call: **not yet performed**.

## 17. Remaining limitations
- Most of the ~1.7 s latency is Gemini waiting to decide the caller has stopped talking; tuning is in Phase 4.
- If Gemini has finished generating but Twilio is still playing buffered audio, a barge-in does not clear it (Phase 4: marks).
- No session resumption when Gemini sends `GoAway` (Phase 4).
- The concurrency limit is per process; multiple replicas need a shared counter (Phase 11).
- Signature URL form for the WebSocket handshake is unconfirmed by documentation; all four forms are accepted and the match is logged as `stream.signature_ok signed_url=…`.

## 18. Next phase
Phase 4: interruptions and turn-taking. Track Twilio playback with marks, clear stale audio on barge-in even after generation ended, handle silence and inactivity, wrap up gracefully at the time limit, tune voice activity detection, and resume the Gemini session on `GoAway`.
