# Phase 5 — AI agent and tool execution

**Status: complete with a simulated call against the real Gemini API and real geocoding (2026-12-08). A real phone call is still to be confirmed.**

## 1. Objective
The voice assistant becomes an agent that acts. Gemini Live selects tools, the backend executes them safely and deterministically, and the agent speaks from real tool results.

## 2. Why this phase is necessary
Until now the agent could only talk. Quotes, availability and bookings must come from backend logic that the model cannot alter, and side effects must be safe against interruptions, retries and model mistakes.

## 3. Architecture
```text
Gemini Live ── tool_call(id, name, args) ──► CallBridge receiver ──► ToolRunner (background task, one lock per call)
                                                                       │
                                                                       ▼
                                   ToolExecutor: registered? → Pydantic args → workflow precondition
                                                 → duplicate side effect? → handler under timeout (side effects shielded)
                                                                       │
                               handlers ── state (CallState in Redis) ─┼─ services: Nominatim geocoder · provider catalog
                                                                       │            (synthetic, ranked) · bookings (Redis)
Gemini Live ◄── FunctionResponse(id, {ok, result|error, next_step, simulated}) ◄────┘
             ◄── "[System note] …" if a cancelled call had already changed something
Caller evidence for confirmations: input transcription + DTMF → CallerInputLog (timestamped)
```

## 4. Dependencies
`tzdata==2026.6` (IANA time zones for provider opening hours; Windows and slim images have none).

## 5. Files
| File | Purpose |
|---|---|
| `backend/app/agent/state.py` | `CallState` (all fields required by the spec), enums, `CallStateStore` (Redis, TTL) |
| `backend/app/agent/workflow.py` | Stage derivation, next-step guidance, preconditions |
| `backend/app/agent/confirmation.py` | Affirmative/negative/cancel phrase rules; `CallerInputLog` |
| `backend/app/agent/instructions.py` | Concrete tool rules; trusted vs. data fields |
| `backend/app/tools/registry.py` | `ToolSpec`, `ToolRegistry`, Gemini declarations from Pydantic schemas (BLOCKING) |
| `backend/app/tools/executor.py` | Validation, authorization, timeouts, idempotency, structured responses, logging |
| `backend/app/tools/definitions.py` | The 16 tools |
| `backend/app/tools/context.py`, `setup.py` | Per-call context; process-wide tool set |
| `backend/app/voice/tool_runner.py` | Off-audio-path execution, cancellation handling, persistence, tool log |
| `backend/app/services/{geo,geocoding,providers,bookings}.py` | Haversine and estimates; Nominatim; synthetic providers and ranking; bookings |
| `docs/build-log/phase_05_agent_tools/booking_sim.py` | Adaptive simulated caller completing a booking with real Gemini |
| `backend/tests/unit/test_tools.py`, `tests/integration/test_agent_tools.py` | 39 new tests |

## 6. Configuration
`GEOCODING_COUNTRY_CODES`, `DEMO_REGION_*`, `DEMO_PROVIDER_COUNT`, `CURRENCY`, `EMERGENCY_NUMBER`, `QUOTE_TTL_SECONDS`, `TOOL_TIMEOUT_SECONDS`. See [docs/setup.md](../../setup.md).

## 7. Tools
`check_safety`, `collect_vehicle_details`, `classify_service_request`, `resolve_location`, `confirm_location`, `find_available_providers`, `calculate_route`, `calculate_eta`, `generate_quote`, `get_service_alternatives`, `confirm_booking`, `create_booking` (side effect), `get_booking_status`, `cancel_booking` (side effect), `send_sms_confirmation` (side effect; real sending in Phase 9), `request_human_handoff` (side effect; transfers via `<Dial>` when configured).

## 8. Safety rules enforced by the backend (not the prompt)
- Danger (not safe, injuries, live traffic, fire/smoke/crash/leak) → `EMERGENCY`; booking tools refuse until the caller is safe; the agent is told to direct them to `EMERGENCY_NUMBER`.
- No provider search without a service and a caller-confirmed location; no quote without the vehicle make.
- `confirm_booking` accepts only the caller's own "yes" (transcribed after the quote) or DTMF 1; hesitation or "no" fails. `create_booking` requires that confirmation bound to the same, unexpired quote.
- Changing the service, location or vehicle voids the quote.
- Cancelling requires the caller to ask; SMS requires the caller's spoken yes after the booking.
- Unknown tools, extra arguments and invalid values are rejected; error messages never echo argument values.

## 9–10. Run
```bash
docker compose up -d --build
powershell.exe -NoProfile -File docs/build-log/phase_05_agent_tools/generate_test_audio.ps1
backend/.venv/Scripts/python docs/build-log/phase_05_agent_tools/booking_sim.py
```

## 11. Testing
`cd backend && python -m pytest -q` (177 tests).

## 12. Expected output (actual run)
```text
   agent: … are you in a safe place, or are you in immediate danger?
  caller: Yes, I am safe. … I am parked in a parking lot, away from the traffic.
   agent: … could you tell me what issue you are experiencing with your vehicle?
  caller: My car battery is dead. The car will not start.
   agent: … could you please tell me the make, model, and colour of your vehicle?
  caller: It is a blue Honda Civic.
   agent: … where are you located so I can dispatch assistance?
  caller: I am at the Holyoke Mall. In Holyoke, Massachusetts.
   agent: I found a match for Holyoke Mall in Ingleside, Holyoke. Is that correct?
  caller: Yes, that is correct.
   agent: … Liberty Auto Rescue can assist you. The simulated price is 120 dollars, with an estimated arrival time
          of 28 minutes. Would you like me to book this service?
  caller: Yes. Please book it.
   agent: Your booking is confirmed! Your booking reference is R-R-5-2-M-S-S-N. …
Tool calls: check_safety ×2, classify_service_request, collect_vehicle_details, resolve_location, confirm_location,
            find_available_providers, generate_quote, confirm_booking, create_booking, send_sms_confirmation
PASS ×10
```

## 13. Common errors
| Symptom | Cause and fix |
|---|---|
| Agent says it cannot find the location | Nominatim unreachable or rate-limited (`geocoding.search` missing, tool error `location_service_unavailable`); check network/`GEOCODING_BASE_URL` |
| "No provider available" | Location outside `DEMO_REGION_*` radius, or outside provider opening hours; move the region |
| Agent keeps asking for confirmation | The caller's yes was not transcribed after the quote, or contained hesitation ("yes, but…") |
| `ZoneInfoNotFoundError` | `tzdata` missing: reinstall requirements |

## 14. Debugging
- `tool.executed tool=… status=… duration_ms=… stage=…` per call (argument names only, never values).
- `redis-cli LRANGE rr:call:<CallSid>:tools 0 -1` and `GET rr:call:<CallSid>:state`.
- Call hash field `workflow_stage`.

## 15. Acceptance criteria
- [x] Native Gemini Live function calling; responses go to the right function-call IDs
- [x] Central registry with names, descriptions, JSON schemas and handlers; only registered tools run
- [x] Deterministic workflow engine and structured call state with every field in the spec
- [x] Pydantic validation, authorization (preconditions, own booking only), timeouts, failure handling, duration recorded
- [x] Duplicate side effects prevented (executor cache + idempotent booking per quote)
- [x] No secrets in tool results; no code execution
- [x] Pricing, availability, authorization in deterministic backend logic
- [x] Gemini selects tools and speaks from real results (live simulation, 10/10)
- [ ] On a real phone call

## 16. Actual test results (2026-12-08)
- `pytest`: **177 passed** (39 new).
- `booking_sim.py`: **10 of 10** with real Gemini and Nominatim; 11 tool calls, all `ok`; latency median 2,414 ms.

## 17. Remaining limitations
- Bookings live in Redis and provider capacity in process memory (Phases 6 and 8: PostgreSQL, transactions).
- Routes and ETAs are straight-line estimates ×1.3, labelled as estimates (Phase 7: OSRM).
- SMS is not sent yet (Phase 9); the tool says so.
- Latency with tools is ~0.7 s higher than without.

## 18. Next phase
Phase 6: PostgreSQL schema (13 tables) with Alembic migrations, asynchronous repositories, bookings that survive restarts, and Redis responsibilities (rate limits, locks, pub/sub).
