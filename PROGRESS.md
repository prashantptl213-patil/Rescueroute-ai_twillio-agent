# RescueRoute AI — Progress

## Phase status

| # | Phase | Status | Verified |
|---|---|---|---|
| 0 | Project foundation and environment setup | ✅ Complete | 2026-12-08 |
| 1 | Twilio incoming telephone call | 🟡 Code and mock tests complete; real call pending | 2026-12-08 (mocks) |
| 2 | Standalone Gemini Live API | ✅ Complete (live API verified; human mic conversation pending) | 2026-12-08 |
| 3 | Twilio bidirectional audio bridge | ✅ Complete (simulated calls with real Gemini; real phone call pending) | 2026-12-08 |
| 4 | Real-time interruptions and turn-taking | ✅ Complete (simulated calls with real Gemini; real phone call pending) | 2026-12-08 |
| 5 | AI agent and tool execution | ⏳ Next | |
| 6 | PostgreSQL and Redis | Pending | |
| 7 | Location intelligence and provider matching | Pending | |
| 8 | Booking and dispatch management | Pending | |
| 9 | SMS notifications and human handoff | Pending | |
| 10 | Next.js live dashboard | Pending | |
| 11 | Security, reliability and production hardening | Pending | |
| 12 | Testing and evaluation | Pending | |
| 13 | Deployment and hackathon submission | Pending | |

## Test results

### Phase 0 (2026-12-08)
| Suite | Result |
|---|---|
| Backend `pytest` (unit + integration, real PostgreSQL/Redis) | 23 passed, 0 failed, 0 skipped |
| `ruff check` | clean |
| Frontend `eslint`, `tsc --noEmit` | clean |
| `docker compose up -d --build` | 4 of 4 services healthy |
| Phase 0 smoke tests (bash and PowerShell) | 5 of 5 passed |

### Phase 1 (2026-12-08)
| Suite | Result |
|---|---|
| Backend `pytest` (unit + integration, real Redis/PostgreSQL) | 59 passed, 0 failed, 0 skipped |
| Phase 1 smoke test (signed mock webhooks, local and through the ngrok tunnel) | 5 of 5 passed |
| Real telephone call | Not yet performed |

Twilio number +1 413 408 6230 (trial account) configured: voice URL `POST {PUBLIC_BASE_URL}/voice/incoming`, status callback `POST {PUBLIC_BASE_URL}/voice/status`. Previous voice URL was `https://demo.twilio.com/welcome/voice/`.

### Phase 2 (2026-12-08)
| Suite | Result |
|---|---|
| Backend `pytest` | 73 passed, 0 failed, 0 skipped |
| `live_check.py` against real `gemini-4-live` (synthesized speech) | 4 of 4 passed; connect 1.7 s; first agent audio 248–473 ms after input ended |
| `mic_test.py --seconds 20` (real mic/headphones) | Streams and playback work; 11.1 s of agent audio played. Two-way conversation with a person not yet verified. |

### Phase 3 (2026-12-08)
| Suite | Result |
|---|---|
| Backend `pytest` | 111 passed, 0 failed, 0 skipped (16 s) |
| Twilio simulator `conversation` with real `gemini-4-live` | 5 of 5 passed; response latency median 1,692 ms, p95 1,714 ms; 0 frames dropped |
| Twilio simulator `interrupt` | `clear` sent 454 ms after barge-in; agent switched to the new request |
| Real phone call | Not yet performed |

### Phase 4 (2026-12-08)
| Suite | Result |
|---|---|
| Backend `pytest` | 138 passed, 0 failed, 0 skipped (24 s) |
| `turn_sim.py playback_barge_in --jitter-buffer 1.0` (real Gemini) | 4 of 4 passed; Gemini had finished, 1.0 s still queued; `clear` 500 ms after the barge-in began, 0.5 s of stale audio discarded |
| `turn_sim.py interrupt` (barge-in while generating) | 3 of 3 passed; `clear` 453 ms after the barge-in began. A real `GoAway` (300 s left) arrived during this run; the session resumed and the call continued |
| `turn_sim.py silence` | 3 of 3 passed; check-ins at 11.6 s and 27.1 s, goodbye at 43.8 s, stream closed at 49.1 s, `end_reason=inactivity` |
| Phase 3 `conversation` regression | 5 of 5 passed; median latency 1,833 ms |
| Real phone call | Not yet performed |

## Known issues
- The Twilio account is a trial: only verified caller IDs can call, calls begin with a trial notice, and SMS can only reach verified numbers.
- Phase 1: no real phone call has reached the backend yet (only signed mock requests).
- Output transcription can be cut short at the end of a turn (seen once: greeting transcript ended "…Are you in"). The audio itself is complete; transcripts are for the dashboard only.
- The barge-in path that only marks can catch ("Gemini finished, caller still hearing") is exercised in simulation with an assumed 1 s extra phone-path buffer; the real buffer size is unmeasured until a real call.
- `/health/ready` is public and lists missing configuration variable names. Revisit in Phase 11.

## Implementation decisions
| Decision | Reason |
|---|---|
| The earlier single-folder prototype moved to `archive/prototype_v1/` | It did not match the required architecture. Kept for reference: its stateful `audioop.ratecv` codec, DTMF-bound confirmation and Nominatim call are reused in later phases. |
| Host ports 55432 (PostgreSQL) and 56379 (Redis), bound to 127.0.0.1 | Ports 5432/6379 are used by another local stack; binding to loopback keeps the data services off the network. |
| `GEMINI_LIVE_MODEL` defaults to `gemini-4-live` | The current stable Live model on Google's models page (checked 2026-12-08); configurable. |
| Gemini tool calls are NON_BLOCKING by default on `gemini-4-live` | From the Live API tools docs. Phase 5 must set `behavior: BLOCKING` for steps such as booking, or handle asynchronous responses with `scheduling`. |
| Gemini Live connection lifetime is about 10 minutes; audio sessions 15 minutes without compression | Phase 4/11 will use `context_window_compression` and session resumption (`go_away`, resumption handles) for long calls. |
| `uvicorn --factory` with `create_app()` | Importing the app has no side effects; tests build apps with explicit settings and never read the developer's `.env`. |
| `uvicorn --proxy-headers` | Twilio signature validation needs the original `https` URL behind ngrok or a load balancer. |
| structlog with redaction | JSON logs outside development; tokens, API keys and URL passwords are masked even in free-text messages. |
| `/health` (liveness) is separate from `/health/ready` (dependencies) | A brief database outage must not cause the orchestrator to restart a healthy process. |
| Twilio signed URL rebuilt from `PUBLIC_BASE_URL`, never from `Host`/`X-Forwarded-*` | Works behind any proxy and cannot be steered by forged headers. |
| Support Twilio's HMAC-SHA256 "Webhook Signature Settings" as well as SHA1 | The installed SDK supports both; the shared key is optional (`TWILIO_WEBHOOK_SHARED_KEY`). |
| Call status updates via a Redis Lua script with status ranks | Twilio does not guarantee callback order; a late `ringing` must not undo `completed`. |
| Caller numbers stored and logged masked (`+1******4321`) | Personal data minimisation; full numbers are needed only for SMS (Phase 9). |
| `/voice/incoming` answers with apology TwiML on internal errors | The caller hears a clear message instead of Twilio's generic application error. |
| `session.receive()` called in a loop; an empty turn means the connection closed | The SDK's `receive()` ends after every model turn. |
| Resampling with `soxr` quality `LQ`, streaming | Measured: HQ adds about 81 ms (8→16 kHz) and 50 ms (24→8 kHz); LQ about 12 ms and 37 ms, and still filters out high frequencies (QQ does not, so 24→8 kHz would distort). `audioop` is deprecated and removed in Python 3.13. |
| System instruction built from sections, with a "no tools yet" section | Before tools exist, the agent states its limits instead of inventing providers or prices. |
| Sliding-window context compression and resumption handles on every session | Lifts the 15-minute audio session limit; handles ready for reconnecting. |
| μ-law via NumPy lookup tables implementing the Sun G.711 reference | Exactly equal to `audioop` for all 65,536 inputs (tested); `audioop` is gone in Python 3.13. |
| Inbound resampling `QQ`, outbound `LQ` (revised from "LQ both ways") | Measured: `LQ` 8→16 kHz holds back ~60 ms, while `QQ` outputs immediately at 71.5 dB SNR. Downsampling needs a real filter: `QQ` passes a 6 kHz tone through at full level (aliasing to 2 kHz), `LQ` suppresses it by 81 dB for ~40 ms. |
| Single-use stream token in `<Parameter>`, plus the handshake signature | Twilio's docs do not pin down the WebSocket signature URL form; the token binds each stream to a call we answered and blocks replays regardless. Stream URLs cannot carry query strings. |
| Inbound queue drops the oldest audio; outbound queue applies backpressure | Late caller audio is worse than a tiny gap; agent audio must never be dropped except on interruption. |
| Only one task writes to the Twilio WebSocket | Frames and `clear` can never interleave. |
| A call that ends while the caller is still on the line is redirected (REST) to spoken TwiML | The caller always hears why the call ended, never silence. |
| `127.0.0.1` instead of `localhost` for local PostgreSQL/Redis | On Windows `localhost` tries IPv6 first; each connection waited 2,064 ms vs 12 ms. The test suite went from 78 s to 16 s. |
| Barge-in from Gemini's `voice_activity` start, not only `Interrupted` | Measured: gemini-4-live streams ~1.2 s ahead of playback and holds `turn_complete` until that audio would have played, so it reports `Interrupted` for most barge-ins. Extra buffering on the phone path is invisible to it; marks show what the caller is still hearing, and `SpeechStarted` while marks are pending triggers `clear`. |
| Outbound messages tagged with a generation number | Audio a task was already queuing when the caller barged in is dropped by the writer instead of playing after `clear`. |
| After our own barge-in mid-generation, Gemini audio is muted until `Interrupted`/`TurnComplete` | Gemini's own interruption arrives slightly later; audio generated in between must not play. |
| Not inferring barge-in from input transcripts | Caller transcripts can arrive after the agent has started answering, which would wrongly cut off the answer. |
| Voice activity detection left at Gemini defaults | Measured: 500 ms silence (high or low end sensitivity) cut the caller off mid-sentence; 700 ms gave 1,688 ms vs 1,875 ms. Tunable via `GEMINI_VAD_*`. |
| Gemini session supervisor with resumption | Twilio reader/writer outlive Gemini connections; on `GoAway` the bridge reconnects with the latest handle when nobody is talking or right after the agent's turn (the ~1.2 s of buffered answer covers the ~1.2 s reconnect), and a timer guarantees it before the deadline. Up to 3 resumptions per call. |
| Silence policy counts from the end of *playback* | Measured with marks, so a long answer is not mistaken for caller silence. A goodbye ends the call only after the caller has heard it; speaking cancels it. |
| System fonts in the frontend instead of `next/font/google` | Docker builds need no network access to Google Fonts. |
| Next.js 16 `output: "standalone"` | Small runtime image that runs as the unprivileged `node` user. |

## Tested versions
Python 3.12.10 · FastAPI 0.165.2 · Pydantic 2.14.4 · SQLAlchemy 2.1.10 · asyncpg 0.32.0 · redis-py 8.2.0 · google-genai 3.8.0 · twilio 9.14.0 · structlog 26.1.0 · pytest 9.2.0 · Next.js 16.5.1 · React 19.3.1 · Tailwind CSS 4.3.3 · PostgreSQL 17 · Redis 7.4 · Docker 29.8.0 / Compose 5.5.1
