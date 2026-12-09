# RescueRoute AI — Progress

## Phase status

| # | Phase | Status | Verified |
|---|---|---|---|
| 0 | Project foundation and environment setup | ✅ Complete | 2026-12-08 |
| 1 | Twilio incoming telephone call | 🟡 Code and mock tests complete; real call pending | 2026-12-08 (mocks) |
| 2 | Standalone Gemini Live API | ✅ Complete (live API verified; human mic conversation pending) | 2026-12-08 |
| 3 | Twilio bidirectional audio bridge | ✅ Complete (simulated calls with real Gemini; real phone call pending) | 2026-12-08 |
| 4 | Real-time interruptions and turn-taking | ✅ Complete (simulated calls with real Gemini; real phone call pending) | 2026-12-08 |
| 5 | AI agent and tool execution | ✅ Complete (simulated call with real Gemini; real phone call pending) | 2026-12-08 |
| 6 | PostgreSQL and Redis | ✅ Complete (simulated call with real Gemini stored in PostgreSQL) | 2026-12-08 |
| 7 | Location intelligence and provider matching | ✅ Complete (live Nominatim/OSRM; GPS link not yet on a real phone) | 2026-12-08 |
| 8 | Booking and dispatch management | ✅ Complete (simulated call → booking → simulated dispatch to COMPLETED) | 2026-12-08 |
| 9 | SMS notifications and human handoff | 🟡 Implemented and tested; real SMS and transfer not yet run (SMS disabled, trial account) | 2026-12-08 |
| 10 | Next.js live dashboard | ✅ Complete (SSE instead of WebSocket; see phase README) | 2026-12-08 |
| 11 | Security, reliability and production hardening | ✅ Complete | 2026-12-08 |
| 12 | Testing and evaluation | ⏳ Next | |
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

### Phase 5 (2026-12-08)
| Suite | Result |
|---|---|
| Backend `pytest` | 177 passed, 0 failed, 0 skipped (30 s) |
| `booking_sim.py` (real `gemini-4-live`, real Nominatim) | 10 of 10 passed: safety → battery → blue Honda Civic → Holyoke Mall (geocoded, read back, confirmed) → provider search → quote $120 / 28 min → caller "Yes, please book it" → server accepted confirmation → booking `RR-52MSSN` → reference read out character by character |
| Response latency with tools | median 2,414 ms, p95 2,931 ms (1.7 s without tools) |
| Real phone call | Not yet performed |

### Phase 6 (2026-12-08)
| Suite | Result |
|---|---|
| Backend `pytest` | 185 passed, 0 failed, 0 skipped (48 s) |
| `alembic upgrade`/`downgrade`/`check` | Clean; head `2d77b4ad2606`, 13 tables |
| Backend container start | Migrated, seeded 120 providers, `/health/ready` ready |
| `booking_sim.py` (real Gemini) | Booking RR-Y922TK stored in PostgreSQL with quote, history, audit, transcript, tool log. The simulator's reference check failed on spoken words and was fixed afterwards. |
### Phase 7 (2026-12-08)
| Suite | Result |
|---|---|
| Backend `pytest` | 199 passed, 0 failed, 0 skipped (53 s) |
| `location_check.py` (real Nominatim, OSRM, running backend) | 9 of 9: address, landmark, city/state, ZIP, invalid → no_match, out-of-area, OSRM routes (10 providers, 1 request, 1.3 s), fallback estimates, GPS link single-use |
| `booking_sim.py` (real Gemini, container with OSRM) | 10 of 10; booking RR-VYC4XQ; provider search 1,232 ms |
### Phase 8 (2026-12-08)
| Suite | Result |
|---|---|
| Backend `pytest` | 207 passed, 0 failed, 0 skipped (56 s) |
| Migration `45ff79d6de32` | Applied by the container at start-up |
| `booking_sim.py` + `dispatch_check.py` (real Gemini, container) | 10 of 10 + 4 of 4: RR-HTYDGK CONFIRMED → ASSIGNED → EN_ROUTE → ARRIVED → IN_PROGRESS → COMPLETED by the simulator; operator API refuses requests without the token; completed booking cannot be cancelled (409) |
| Incident | The first version of `dispatch_check.py` cancelled the still-active booking RR-CSNH6E with its "cancel after completion" probe. The script was fixed to probe only COMPLETED bookings. |
### Phase 9 (2026-12-08)
| Suite | Result |
|---|---|
| Backend `pytest` | 216 passed, 0 failed, 0 skipped (61 s) |
| Container | Migration head `2c1f3e7eb40c`; `/sms/status` and `/voice/handoff-whisper/*` refuse unsigned requests (403) |
| Real SMS / real transfer | Not yet performed: needs `ENABLE_SMS=true`, `ENABLE_HUMAN_HANDOFF=true` and verified numbers on the trial account |
### Phase 10 (2026-12-08)
| Suite | Result |
|---|---|
| Backend `pytest` | 223 passed, 0 failed, 0 skipped (68 s) |
| Frontend | `tsc`, `eslint`, `next build` clean |
| Live stream | booking_sim (real Gemini) → RR-82NBHS: call, transcript, tool, booking and simulator status events arrived live; one SSE connection held 90 s after the timeout fix |
| Browser | Headless Chrome: all tabs render, live status, 18 map tiles, 122 markers, no console errors (screenshots in `docs/build-log/phase_10_dashboard/screenshots/`) |
### Phase 11 (2026-12-08)
| Suite | Result |
|---|---|
| Backend `pytest` | 231 passed, 0 failed, 0 skipped (75 s) |
| Live container | Security headers present; retention ran (0 rows); 20 wrong tokens → 429, right token still accepted |
| booking_sim (real Gemini) | 12/12 including new AI-disclosure checks (RR-5J2F6Q) |

## Known issues
- The Twilio account is a trial: only verified caller IDs can call, calls begin with a trial notice, and SMS can only reach verified numbers.
- Phase 1: no real phone call has reached the backend yet (only signed mock requests).
- Output transcription can be cut short at the end of a turn (seen once: greeting transcript ended "…Are you in"). The audio itself is complete; transcripts are for the dashboard only.
- The barge-in path that only marks can catch ("Gemini finished, caller still hearing") is exercised in simulation with an assumed 1 s extra phone-path buffer; the real buffer size is unmeasured until a real call.
- Response latency rises to ~2.4 s median once tools are declared (Gemini decides on and waits for tool calls). Phase 12 measures and tunes this.
- Phase 6 moved bookings and provider capacity to PostgreSQL. Transcripts and tool logs are archived there when a call ends; a mid-call crash loses them once their Redis keys expire.
- Gemini once repeated the quote sentence within one turn after a tool response (Phase 6 run); prompt tuning in Phase 12.
- Branches from Phase 4 on are committed locally; pushing needs the repository owner's GitHub credentials.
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
| Tool argument schemas generated from Pydantic models (refs inlined, `Optional` flattened) | One definition drives both what Gemini sees and what the backend validates. |
| All tools declared `BLOCKING` | The agent must not talk past an action whose outcome it does not know yet. |
| Workflow preconditions enforced in the executor | The model chooses tools; the backend decides whether a step is allowed (no provider search before a confirmed location, no booking without confirmation). |
| Booking confirmation and SMS consent verified from the caller's own transcribed words or DTMF 1 after the quote/booking | The model cannot fabricate consent. Hesitant or negative phrasing is not a yes; the check waits 1.5 s for late transcription. Seen live: the model called the SMS tool after the caller said "No, that is all". |
| Side-effect tools shielded from cancellation and timeouts, results cached per call, booking idempotent per quote ID | Cancelling audio never cancels a half-written booking; a repeated call returns the same booking. A cancelled-but-completed action is reported to Gemini as a system note. |
| Tool results carry trusted `instruction`/`next_step` fields; everything else is data | Geocoder labels and provider names are external text and could carry prompt injection. |
| Bookings in PostgreSQL: one transaction, conditional capacity `UPDATE … RETURNING`, unique quote and idempotency key | No double bookings and no overbooking even with concurrent requests (tested with 5 parallel creates and a last-slot race). |
| Migrations at container start under `pg_advisory_xact_lock`, taken inside Alembic's transaction | Several replicas can start together. Taking the lock before the transaction made Alembic silently roll back (found and fixed). |
| Calls archived from Redis to PostgreSQL when the stream ends | Redis stays the low-latency live store; PostgreSQL keeps the record. Upserts make archiving idempotent. |
| Per-caller rate limit keyed by HMAC of the number | Abuse and cost control without storing phone numbers in Redis. |
| Live events on Redis pub/sub and a capped stream | The dashboard gets pushes, and can catch up from the stream after reconnecting. |
| One OSRM `table` request for the nearest eligible providers, cached, 60 s cool-down after a failure | One round trip (~1.2 s) instead of one per provider; a dead routing server costs one timeout per minute, not one per search. |
| Ranking components normalised against fixed bounds (not min-max over candidates) | A provider's score does not depend on who else is eligible; one candidate is not automatically "perfect". Weights are configurable and normalised. |
| ETAs always reported as estimates, with their basis | OSRM has no live traffic and providers are simulated. |
| ZIP codes geocoded with a structured `postalcode` query | Free-text "01089" can match house numbers or roads. |
| Out-of-area places never offered for confirmation | The agent cannot book a simulated provider for a place outside the demo region. |
| GPS link: random single-use token bound to the call, strict-CSP page, consent checked from the caller's words | A phone call has no GPS. The link shares a position only when the caller taps Share and the browser grants permission. |
| Caller's full number read from Twilio's call record when texting | The full number is never stored by RescueRoute. |
| Quote revalidated inside the booking transaction under a row lock (same call, OPEN, not expired) | The model's copy of a quote cannot outlive the database's; concurrent duplicates waiting on the lock return the winner's booking. |
| Dispatch through one `DispatchService` (transition check, history, audit, event, listeners) | Agent, operator API and simulator all change status the same way; notifications plug in as listeners and can never undo a change. |
| Simulator under a Redis lease | Only one replica advances bookings. |
| Returning callers verified by an HMAC of the phone number (`caller_key`) | A booking can be checked or cancelled only from the number that made it; the number itself is never stored; three failed lookups per call. |
| Operator API with bearer `DASHBOARD_TOKEN`, constant-time compare, 503 when unset | Never open by default; cancellation needs a reason for the audit trail. |
| Nominatim with 1 request/s, identifying User-Agent, cache, `countrycodes`, viewbox bias | Usage policy of the public server; results sorted by distance to the service region. |
| Synthetic providers generated deterministically around a configurable region | Reproducible demos; every provider name carries "(simulated)". |
| `tzdata` pinned | Windows and slim images have no IANA time zone database for provider opening hours. |
| System fonts in the frontend instead of `next/font/google` | Docker builds need no network access to Google Fonts. |
| Next.js 16 `output: "standalone"` | Small runtime image that runs as the unprivileged `node` user. |

## Tested versions
Python 3.12.10 · FastAPI 0.165.2 · Pydantic 2.14.4 · SQLAlchemy 2.1.10 · asyncpg 0.32.0 · redis-py 8.2.0 · google-genai 3.8.0 · twilio 9.14.0 · structlog 26.1.0 · pytest 9.2.0 · Next.js 16.5.1 · React 19.3.1 · Tailwind CSS 4.3.3 · PostgreSQL 17 · Redis 7.4 · Docker 29.8.0 / Compose 5.5.1
