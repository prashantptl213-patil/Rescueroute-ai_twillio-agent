# Phase 8 — Booking and dispatch management

**Status: complete (2026-12-08).** A simulated telephone call with the real Gemini API produced a booking in PostgreSQL. A simulated provider then took that booking through every dispatch step to COMPLETED.

## 1. Objective
Complete the roadside assistance workflow: a booking that is revalidated at the moment it is made, a full status lifecycle, operators who can act on bookings, and authorized cancellation.

## 2. Why this phase is necessary
In Phase 6, bookings stopped at CONFIRMED. Nothing moved them along, operators had no way to act on them, and a caller who rang back could neither check nor cancel their booking. A quote was trusted as long as the agent still held it, even after it had been superseded or had expired in the database.

## 3. Architecture
```text
Gemini ─► confirm_booking (caller's own yes / DTMF 1, bound to quote) ─► create_booking
   PgBookingStore.create — ONE transaction:
     upsert call (+ caller_key) and service request
     SELECT quote … FOR UPDATE ─► same call? status OPEN? not expired?           (else QuoteNotValid)
     UPDATE providers SET jobs+1 WHERE available AND jobs<max AND offers service  (else ProviderUnavailable)
     INSERT booking (unique quote, unique idempotency key) ─► history ─► audit
   ─► event booking.created

DispatchService.change_status(reference, status, actor)        ◄── operator API (Bearer DASHBOARD_TOKEN)
   validate transition ─► update + history + audit (one tx)    ◄── cancel_booking tool (caller asked)
   ─► event booking.status ─► listeners (Phase 9: SMS updates) ◄── DispatchSimulator (Redis lease, 1 replica)

DispatchSimulator, every 5 s: expire stale OPEN quotes; advance simulated bookings
   CONFIRMED ─30 s─► ASSIGNED ─30 s─► EN_ROUTE ─ETA×0.1─► ARRIVED ─30 s─► IN_PROGRESS ─30 s─► COMPLETED

Returning caller: lookup_booking(reference) ─► booking's call.caller_key == this call's caller_key?
   (HMAC of the phone number; the number is never stored) ─► status / cancel allowed
```

## 4. Dependencies
None new.

## 5. Files
| File | Purpose |
|---|---|
| `backend/app/services/bookings.py` | Quote revalidation under row lock; service recheck; `get_for_caller`; `expire_quotes`; `status_changed_at` |
| `backend/app/services/dispatch.py` | `DispatchService` (transitions, events, listeners), `DispatchSimulator`, read models |
| `backend/app/api/auth.py` | Operator bearer-token check (constant time; off when no token is configured) |
| `backend/app/api/bookings.py` | `GET /api/bookings`, `GET /api/bookings/{ref}`, `POST /api/bookings/{ref}/status` |
| `backend/app/tools/definitions.py` | `lookup_booking`; authorized `get_booking_status` and `cancel_booking`; quote errors |
| `backend/app/utils/privacy.py`, `voice/twilio_webhook.py` | `caller_key()` keyed hash, stored with the call |
| `backend/migrations/versions/20261208_45ff79d6de32_…py` | `calls.caller_key` (indexed), `bookings.status_changed_at` |
| `docs/build-log/phase_08_dispatch/dispatch_check.py` | Follows a booking through the operator API (non-destructive) |
| `backend/tests/integration/test_dispatch.py` | 8 new tests |

## 6. Configuration
| Variable | Default | Purpose |
|---|---|---|
| `DISPATCH_SIMULATION` | `true` | Simulated providers move bookings along |
| `DISPATCH_STEP_SECONDS` | `30` | Time spent in each non-driving step |
| `DISPATCH_TIME_SCALE` | `0.1` | Driving time is the quoted ETA multiplied by this |
| `CALLER_KEY_SECRET` | `TWILIO_AUTH_TOKEN` | Secret for caller-number hashes |
| `DASHBOARD_TOKEN` | — | Bearer token for the operator API (≥ 32 characters) |

## 7. Booking statuses and transitions
`REQUESTED → QUOTED → CONFIRMED → ASSIGNED → EN_ROUTE → ARRIVED → IN_PROGRESS → COMPLETED`. Any active status can go to `CANCELLED` (except IN_PROGRESS) or `FAILED`. COMPLETED, CANCELLED and FAILED are final. A request for any other transition gets a 409 (API) or `cannot_cancel` (agent). Leaving an active status frees the provider's slot.

## 8. Transaction requirements (spec) → implementation
| Requirement | How |
|---|---|
| Database transactions | One transaction for booking creation; one per status change |
| Idempotency keys | `booking:{call}:{quote}` unique, plus a unique quote. Duplicates return the existing booking. |
| No conflicting provider reservations | Conditional `UPDATE … RETURNING` capacity take (tested: last-slot race) |
| Recheck provider availability | Same `UPDATE`: available, has capacity, still offers the service |
| Validate quote expiration | Checked by the tool, and again inside the transaction against the locked database row. Superseded quotes and quotes from another call are refused too. |
| Status history | `booking_status_history` row and `audit_logs` row on every change |
| Authorized cancellation | Caller: must ask on this call, and own the booking (same call, or same number by keyed hash). Operator: token and a required reason. |
| Failed or partially completed operations | Side effects shielded from cancellation. Listener or event failures never undo a status change. Concurrent duplicates waiting on the row lock return the winner's booking. Stale quotes are expired. Shutdown waits for call archives. |

## 9–10. Run
```bash
docker compose up -d --build backend                      # applies migration 45ff79d6de32
backend/.venv/Scripts/python docs/build-log/phase_05_agent_tools/booking_sim.py
backend/.venv/Scripts/python docs/build-log/phase_08_dispatch/dispatch_check.py --reference RR-XXXXXX --minutes 9
curl -H "Authorization: Bearer $DASHBOARD_TOKEN" http://127.0.0.1:8000/api/bookings?limit=5
```

## 11. Testing
`cd backend && .venv/Scripts/python -m pytest -q`. The integration tests cover:
- expired, superseded and foreign quotes
- a provider that stopped offering the service
- the full lifecycle with events and a failing listener
- the simulator schedule and its lease
- every operator API path (401/422/404/409/503)
- reference normalisation
- the webhook storing only a keyed hash
- returning-caller lookup, status and cancel, including refusal for a different number, the attempt limit and withheld numbers

## 12. Expected output (actual run)
See section 16.

## 13. Common errors
| Symptom | Cause | Fix |
|---|---|---|
| `503 Operator access is not configured` | `DASHBOARD_TOKEN` not set | Generate one (see docs/setup.md) |
| `409 Transition not allowed` | For example COMPLETED → CANCELLED, or skipping steps | Follow the lifecycle; use FAILED for jobs that went wrong |
| Bookings never leave CONFIRMED | `DISPATCH_SIMULATION=false`, or the Redis lease is held by a stopped replica (expires after 15 s) | Enable it, or move bookings through the operator API |
| Returning caller "not found" | Different phone number, withheld number, or `CALLER_KEY_SECRET` / Twilio token changed since the booking | Expected. The agent offers a new request. |

## 14. Debugging
- Look for `booking.status_changed` (reference, previous, status, actor) and `dispatch.simulator_tick_failed` in the logs.
- `redis-cli GET rr:lock:dispatch-simulator` shows which replica simulates.
- `select reference,status,status_changed_at from bookings order by created_at desc limit 5;`

## 15. Acceptance criteria
| Criterion | Result |
|---|---|
| A caller completes a service request by phone, and a valid booking is persisted in PostgreSQL | ✅ simulated phone call with real Gemini (section 16). A real handset call is still pending (trial account). |
| All seven service categories supported, emergencies escalated rather than booked | ✅ since Phase 5 (booking tools refuse in an emergency) |
| Server-enforced confirmation bound to the quote; voice and DTMF; not bypassable by the model | ✅ since Phase 5, now also revalidated inside the transaction |
| Booking statuses and lifecycle | ✅ |
| Transaction requirements | ✅ (section 8) |

## 16. Actual test results (2026-12-08)
- `pytest`: **207 passed**, 0 failed, 0 skipped (56 s). `ruff check` and `ruff format --check` are clean.
- The container applied migration `2d77b4ad2606 → 45ff79d6de32` at start-up.
- `booking_sim.py` (real Gemini): 10 of 10, booking **RR-CSNH6E**.
  - The simulator moved it CONFIRMED → ASSIGNED (+35 s) → EN_ROUTE (+30 s).
  - My first version of `dispatch_check.py` then sent its "a completed booking cannot be cancelled" probe while the booking was still EN_ROUTE, so the booking really was cancelled by `operator:dashboard`. This was a bug in the check script, not in the backend.
  - The script now sends that probe only for COMPLETED bookings.
- Server logs show three earlier bookings (RR-Y922TK, RR-AJNCN8, RR-VYC4XQ) taken all the way to COMPLETED by the simulator. For RR-VYC4XQ, EN_ROUTE → ARRIVED took 151 s for a 25-minute ETA at scale 0.1.
- `dispatch_check.py --reference RR-VYC4XQ`: 4 of 4 PASS (token required, completed, full history, completed booking cannot be cancelled → 409).
- **Fresh end-to-end run:**
  - `booking_sim.py` passed 10 of 10, with booking **RR-HTYDGK** (battery, Liberty Auto Rescue (simulated), quoted ETA 31 min).
  - `dispatch_check.py` passed **4 of 4**. History: CONFIRMED 08:47:30 (agent) → ASSIGNED 08:48:01 → EN_ROUTE 08:48:31 → ARRIVED 08:51:42 (191 s, ETA 31 min × 0.1) → IN_PROGRESS 08:52:12 → COMPLETED 08:52:42, all by the simulator.
  - An earlier attempt stopped at location confirmation because the simulator had no answer for "Is it the Holyoke Mall…?". The simulator was widened; this was not a backend issue.

## 17. Remaining limitations
- Dispatch is simulated: no real provider receives the job. The simulator compresses driving time by `DISPATCH_TIME_SCALE`.
- One operator identity (`operator:dashboard`) per token. Per-operator accounts (the `operators` table) come with the dashboard hardening in Phases 10–11.
- A returning caller who also wants a new booking on the same call is limited to their linked booking's status and cancellation.

## 18. Next phase
Phase 9 — SMS notifications and human handoff: confirmation, status-update and cancellation texts with delivery callbacks and a notification log, and a whisper summary for the human agent.
