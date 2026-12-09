# Phase 11 — Security, reliability and production hardening

**Status: complete (2026-12-08).** Each requirement in the specification was checked against the code (section 8). Most had already been built and tested in Phases 1–10. This phase added the missing pieces:
- data retention
- daily cost budgets
- security headers
- operator-token throttling
- database and interruption latency recording
- a safe geocoding retry
- automated disclosure checks

## 1. Objective
Make the system safe to expose to the internet. It must handle expected failures without leaking information, creating unauthorized bookings or reporting success that did not happen.

## 2. Why this phase is necessary
The earlier phases each secured their own surface. What was missing:
- a limit on daily spend
- removal of personal data over time
- browser-level protections
- a brake on token guessing
- a few measurements the specification asks for
- an overall check that nothing was forgotten

## 3. Architecture (additions)
```text
HTTP request ─► RequestContext (request ID) ─► SecurityHeaders ─► CORS ─► route
                                               nosniff, DENY, no-referrer, CSP default-src 'none',
                                               HSTS (https deployments), no-store on /api /l /voice /sms
/voice/incoming ─► signature ─► per-caller rate limit ─► concurrent-call limit ─► DAILY CALL BUDGET ─► stream token
NotificationService.send ─► log row ─► DAILY SMS BUDGET (fails closed) ─► Twilio
Operator API ─► right token? accept : count failure per address ─► over limit? 429 + Retry-After : 401
RetentionTask (all replicas; Redis SET NX guard ⇒ one purge per hour)
   ─► transcripts deleted · descriptions, vehicle, place text cleared · position → ~1 km
   ─► caller hash cleared · consent words, cancel reasons, notes, handoff summaries cleared · old events trimmed
SQLAlchemy cursor events ─► db.slow_query (SQL text only) when > SLOW_QUERY_MS
CallMetrics ─► + gemini_connect_ms, interruption_clear_median_ms ─► calls.metrics ─► dashboard analytics
```

## 4. Dependencies
None new.

## 5. Files
| File | Purpose |
|---|---|
| `backend/app/services/retention.py` | `RetentionService.purge`, `RetentionTask` |
| `backend/app/middleware/security_headers.py` | Defensive response headers |
| `backend/app/utils/budget.py` | Daily Redis budgets (calls, SMS) |
| `backend/app/api/auth.py` | Failed-token throttling (the right token is never blocked) |
| `backend/app/database/connection.py` | Slow-query logging |
| `backend/app/services/geocoding.py` | One retry for fast failures |
| `backend/app/voice/call_bridge.py` | Gemini connect and interruption-to-clear latency |
| `backend/app/voice/twilio_webhook.py`, `services/notifications.py` | Call and SMS budgets |
| `frontend/next.config.ts` | Dashboard CSP and security headers; no `X-Powered-By` |
| `docs/build-log/phase_05_agent_tools/booking_sim.py` | New checks: AI disclosure in the first turn, "simulated" said |
| `backend/tests/integration/test_hardening.py` | 7 new tests (plus 1 geocoder test and stronger interruption assertions) |

## 6. Configuration (new)
| Variable | Default | Purpose |
|---|---|---|
| `MAX_CALLS_PER_DAY` | `200` | Calls answered per UTC day; later callers hear "lines busy" (0 = no limit) |
| `MAX_SMS_PER_DAY` | `50` | Texts per UTC day; later ones are logged as failed `daily_limit` (0 = no limit) |
| `DATA_RETENTION_DAYS` | `30` | Personal data removed after this (0 = keep; development only) |
| `OPERATOR_AUTH_FAILURE_LIMIT` / `_WINDOW_SECONDS` | `20` / `600` | Wrong tokens per address before 429 |
| `SLOW_QUERY_MS` | `250` | Slow-query log threshold |

## 7. Decisions
- **The SMS budget fails closed; the call budget fails open.** If Redis cannot be reached, a text is not sent (it costs money and is not urgent), but a caller is still answered.
- **Throttling never blocks the right token.** Behind ngrok or Docker, every request comes from the same address, and Uvicorn trusts `X-Forwarded-For` (needed for the tunnel). An address-based block could therefore lock the real operator out, or be dodged with a forged header. My first version blocked the right token too; the live check showed that one bad client could lock everyone out, so it was changed. Brute force is not a realistic threat: the token is 32 random bytes.
- **Retention keeps aggregates.** Bookings, statuses, prices, timings and masked numbers stay, so dashboard history and analytics keep working. Free text and anything that identifies the caller goes.
- **Geocoding retries only fast failures** (connection refused, 429, 502–504), once, after the 1-second pacing interval. A timeout already used 5 of the tool's 8 seconds, so it is not retried. Routing is not retried: OSRM has a fallback estimate and a cool-down (Phase 7).
- **No nonces in the dashboard CSP.** The page is prerendered as static, and nonces would force dynamic rendering. `connect-src` is limited to the backend, and `img-src` to the OSM tile server.

## 8. Requirement matrix
**Security**
| Requirement | Implementation | Evidence |
|---|---|---|
| Twilio HTTP and WebSocket signatures | `TwilioForm` on every webhook; signed WebSocket upgrade plus single-use, call-bound stream token | Phases 1 and 3 tests; `stream.signature_ok` in logs |
| Reverse proxies and public URL reconstruction | Signatures are checked against `PUBLIC_BASE_URL` + path, not the internal URL | Phase 1 tests |
| HTTPS and WSS | Staging and production refuse to start without an https `PUBLIC_BASE_URL`; the stream URL is derived as wss; HSTS when https | Config tests; this phase's header test |
| Validate payloads | Pydantic models for every webhook and API body; path patterns (`CA…`, references); tool arguments validated before execution | Phases 1, 5, 8 and 10 tests |
| Protect dashboard APIs | Bearer token, constant-time compare, 503 when unset, failed-attempt throttle | Phases 8 and 10, plus this phase |
| Authentication and authorization | Operator token for operators. Callers may act only on their own booking (same call, or same number by keyed hash). | Phase 8 tests |
| CORS | Explicit origins, no credentials, explicit methods and headers | Phase 10 preflight test |
| Rate limits | Per caller number; per operator address (failures); concurrent calls; daily calls and texts | Phase 1 and this phase |
| Prompt injection cannot bypass business rules | Booking needs the caller's own transcribed yes or DTMF 1, bound to the quote; consent for texts comes from the caller's words; no booking during an emergency; workflow-stage preconditions | Phases 5 and 9 tests |
| No unauthorized tool execution | Tool allowlist registry; `not_allowed_now` outside the right stage; side-effect cache; ownership check for status and cancel | Phases 5 and 8 tests |
| Personal information | Numbers masked or keyed-hashed (never stored in clear); plate kept out of the handoff summary; map positions rounded; retention | Phases 6, 8, 9 and 10, plus this phase |
| Redact logs | structlog processor redacts secret-named keys, API keys, bearer tokens and URL passwords; numbers masked before logging; slow queries log SQL text only | Phase 0 tests; this phase's slow-query test |
| Never expose API keys | `SecretStr` settings; `check_env` prints names only; browser bundle gets `NEXT_PUBLIC_*` only; docs off in production | Phase 0 |
| PostgreSQL and Redis not public | Compose publishes them on 127.0.0.1 only (55432, 56379) | `docker-compose.yml` |
| Short-lived location tokens | Single use, bound to the call, 15 minutes | Phase 7 tests |
| Configurable data retention | `DATA_RETENTION_DAYS` | This phase's tests and live run |
| Caller disclosure and consent | Agent introduces itself as an AI and says prices and providers are simulated; texts only with the caller's own yes | booking_sim checks (section 16); Phase 9 consent tests |

**Reliability**
| Requirement | Implementation |
|---|---|
| Network timeouts | Explicit timeouts: Gemini connect, tools (8 s), geocoding (5 s), routing (4 s), database connect (5 s) and pool (10 s), Redis (3 s) |
| Gemini session failures | Session resumption with handle; on failure the caller hears a message and is redirected (Phases 3–4) |
| Twilio disconnections | `stop` or socket close ends the bridge; state archived; transcripts flushed |
| Malformed audio | Bad messages counted and ignored; the stream closes after repeated garbage (Phase 3 test) |
| Unavailable providers | Capacity taken atomically at booking; "no providers" path; service recheck (Phase 8) |
| Database failures | Readiness reports it; archive failures logged, call unaffected; status-change listeners isolated |
| Redis failures | Rate limits and budgets fail open for callers; events best effort; dashboard stream reconnects |
| Routing and geocoding failures | Labelled straight-line estimate; OSRM cool-down; geocoder retry for fast failures |
| Retries with backoff where safe; none for non-idempotent actions | Geocoding retry only. Bookings and texts are never retried automatically; idempotency keys make replays harmless. |
| Graceful shutdown | Live calls told goodbye, simulator and retention stopped, archives awaited (15 s) |
| Session resumption | Gemini Live resumption handle (Phase 4) |
| Health and readiness | `/health`, `/health/live`, `/health/ready` |
| Concurrent call limit, maximum duration | `MAX_CONCURRENT_CALLS`; `MAX_CALL_DURATION_SECONDS` with a wrap-up warning |
| Cost controls | Daily call and SMS budgets, per-caller limit, concurrency, duration, inactivity hang-up |

**Observability** (all per call in `calls.metrics` and on the dashboard)
| Measurement | Field |
|---|---|
| Call duration | `duration_s` |
| Gemini connection latency | `gemini_connect_ms` (new) |
| End of speech to first audible response | `response_latency_median_ms`, `response_latency_p95_ms`; `first_audio_ms` |
| Audio conversion latency | `inbound_convert_avg_us` |
| Tool execution latency | `tool_execution_logs.duration_ms`; dashboard tool table |
| Database query latency | `db.slow_query` log over `SLOW_QUERY_MS` (new) |
| Interruption handling latency | `interruption_clear_median_ms`: detection to "clear" sent to Twilio (new) |
| Error rates; booking completion | Tool failures; call end reasons; bookings by status (dashboard analytics) |
| Correlation | `request_id` on every request and `call_sid` bound in call logs |

## 9–10. Run
```bash
docker compose up -d --build backend frontend
curl -sI http://127.0.0.1:8000/health/live         # security headers
docker compose logs backend | grep retention.purged  # one purge per hour
```

## 11. Testing
`cd backend && .venv/Scripts/python -m pytest -q` covers:
- headers (including HSTS on and off, and the GPS page keeping its own CSP)
- throttling (401 → 429, missing token counts, right token still accepted)
- daily call budget
- SMS budget, including failing closed when Redis is down
- retention (old data purged, recent data untouched, bookings kept, coarse position, events trimmed, 0 keeps everything)
- slow-query log without parameter values
- geocoder retry rules (503 retried, timeout not, connection error retried once)
- interruption and Gemini connect metrics stored with the call

## 12. Expected output (actual run)
See section 16.

## 13. Common errors
| Symptom | Cause | Fix |
|---|---|---|
| Callers hear "lines busy" all day | `MAX_CALLS_PER_DAY` reached | Raise it, or wait for the next UTC day (`redis-cli GET rr:budget:calls:YYYYMMDD`) |
| Texts fail with `daily_limit` | `MAX_SMS_PER_DAY` reached, or Redis unreachable | Raise it, or check Redis |
| Dashboard shows "Too many failed attempts" | More than 20 wrong tokens from this address in 10 minutes | Use the right token; it is always accepted |
| Transcripts disappear | `DATA_RETENTION_DAYS` passed | Expected; set 0 only in development |

## 14. Debugging
Look for `retention.purged`, `db.slow_query`, `auth.operator_throttled`, `call.daily_budget_reached`, `sms.daily_budget_reached` and `geocode.retry` in the logs.

## 15. Acceptance criteria
| Criterion | Result |
|---|---|
| Expected failures do not leak information | ✅ Generic error bodies; secrets redacted; numbers masked; strict headers |
| No unauthorized bookings | ✅ Server-enforced confirmation and ownership (Phases 5 and 8), rechecked in the transaction |
| No incorrect success reports | ✅ Tools report `delivery_confirmed: false`, `estimate` labels, `daily_limit` and `sms_disabled` explicitly |

## 16. Actual test results (2026-12-08)
- `pytest`: **231 passed**, 0 failed, 0 skipped (75 s). `ruff` clean. Frontend `tsc`, `eslint` and `next build` clean.
- Live container:
  - The backend sends nosniff, DENY, no-referrer, `default-src 'none'` and HSTS (because `PUBLIC_BASE_URL` is https). The dashboard sends its CSP, and `X-Powered-By` is gone.
  - Retention ran at start-up: 0 rows, since no data is older than 30 days.
  - 22 wrong tokens gave 401 × 20 and then 429 (`Retry-After: 600`), while the right token still got 200. The counter was cleared afterwards.
- The dashboard under the new CSP, in headless Chrome: live stream connected, 18 map tiles, markers drawn, no console errors.
- `booking_sim.py` (real Gemini): **12 of 12**, including the two new disclosure checks; booking **RR-5J2F6Q**. An earlier run gave booking RR-EQYWAT, and its stored metrics show `gemini_connect_ms` 1346.6 and median response latency 2589 ms.
- Bug found by the live check and fixed: the first throttle design could lock out the real operator (section 7).

## 17. Remaining limitations
- One shared operator token. There are no per-operator accounts or roles yet; the audit actor is `operator:dashboard`.
- Daily budgets count per UTC day, not per rolling 24 hours.
- The disclosure is spoken by the model, following its instructions. It is checked by the simulator, which passed in one run, but it is not a fixed recording. A `<Say>` before the stream would guarantee it, at the cost of a slower, robotic start.
- The dashboard CSP allows inline scripts (Next.js bootstrap on a static page).
- No external error tracking or metrics backend; logs are structured JSON for one to be attached.

## 18. Next phase
Phase 12 — Testing and evaluation: a 100+ scenario evaluation dataset, measured accuracy and latency against the targets, and an evaluation report that keeps mocked, integration and real telephone tests separate.
