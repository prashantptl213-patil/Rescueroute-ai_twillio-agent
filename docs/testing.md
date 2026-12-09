# Testing

RescueRoute AI is tested at four levels. They are kept apart because they prove different things, and a result from one level is never reported as a result of another.

| Level | What is real | What is simulated | How to run |
|---|---|---|---|
| 1. Unit tests | The code under test | Gemini, Twilio, geocoder, router, SMS (fakes) | `pytest tests/unit` |
| 2. Integration tests | FastAPI app, PostgreSQL, Redis, WebSocket handling, signatures | Gemini Live (scripted fake session), Twilio (signed fake requests and media frames), SMS | `pytest tests/integration` |
| 3. Simulated calls and evaluation | **Gemini Live model**, tools, PostgreSQL, Redis, Nominatim, OSRM | The caller (synthetic speech or text) and Twilio's network | Phase simulators; `evaluation/eval_runner.py` |
| 4. Real telephone tests | Everything, including the phone network | Nothing except the providers | A person calls the Twilio number |

## 1–2. Automated tests

Requirements: the data services running (`docker compose up -d postgres redis`). The suite creates and migrates its own database (`rescue_test`) and uses Redis database 15, so it never touches development data.

```bash
cd backend
python -m pytest -q              # everything
python -m pytest -q tests/unit   # fast, no services needed
ruff check . && ruff format --check .
```

Frontend:

```bash
cd frontend
npm run lint && npx tsc --noEmit && npm run build
```

GitHub Actions runs all of these, plus both Docker image builds, on every push to `main` and every pull request.

### Coverage of the required areas

| Area | Tests |
|---|---|
| μ-law decoding and encoding | `unit/test_audio_bridge.py`: `test_encode_matches_audioop_for_every_sample`, `test_decode_matches_audioop_for_every_byte`, `test_roundtrip_error_is_within_g711_quantisation` |
| Audio resampling | `unit/test_audio_bridge.py`: `test_streaming_matches_whole_signal_resampling[…]`, `test_resampled_length_is_correct`, `test_bridge_resamplers_are_low_latency`, `test_outbound_filter_suppresses_aliasing` |
| Tool argument validation | `unit/test_tools.py`: `test_invalid_and_extra_arguments_are_rejected_without_echoing_values`, `test_unknown_tool_and_response_id_preserved`, `test_preconditions_block_skipping_steps` |
| Safety rules | `unit/test_tools.py`: `test_safety_rules[…]` (8 cases), `test_emergency_stops_the_booking_flow` |
| Location validation | `unit/test_location_matching.py`: `test_geocoder_zip_codes_precision_and_validation`; `unit/test_tools.py`: `test_location_failures_never_invent_coordinates`; `integration/test_location.py` |
| Haversine distance | `unit/test_tools.py`: `test_haversine_and_estimates` |
| Provider filtering | `unit/test_location_matching.py`: `test_ineligible_providers_are_excluded`; `unit/test_tools.py`: `test_matching_excludes_ineligible_and_ranks_best_first`, `test_reservation_respects_capacity` |
| Provider ranking | `unit/test_location_matching.py`: `test_weights_change_the_ranking`, `test_component_scores_use_fixed_bounds`, `test_a_providers_score_does_not_depend_on_the_other_candidates` |
| Quote calculation | `unit/test_tools.py`: `test_quote_price_calculation`, `test_expired_quote_cannot_be_booked`, `test_changing_location_or_service_voids_the_quote` |
| Confirmation validation | `unit/test_tools.py`: `test_full_workflow_and_server_enforced_confirmation`, `test_yes_before_the_quote_does_not_count`, `test_dtmf_one_confirms`, `test_affirmative[…]`, `test_not_affirmative[…]` |
| Booking idempotency | `integration/test_agent_tools.py`: `test_booking_flow_persists_and_is_idempotent`; `integration/test_persistence.py`: `test_concurrent_duplicate_requests_create_one_booking`, `test_last_slot_cannot_be_taken_twice` |
| Booking status transitions | `unit/test_tools.py`: `test_booking_status_transitions`; `integration/test_persistence.py`: `test_status_transitions_release_capacity`; `integration/test_dispatch.py` |
| Twilio webhook responses | `integration/test_voice_webhook.py` (13 tests), `unit/test_twilio_signature.py`, `unit/test_twiml_and_privacy.py` |
| WebSocket event handling | `integration/test_media_stream.py` (16 tests), `integration/test_turn_taking.py` |
| Gemini Live adapter with mocked sessions | `unit/test_gemini_live.py` (19 tests); `integration/test_media_stream.py`: `test_system_instruction_and_audio_config_sent_to_gemini`, `test_gemini_unavailable_caller_hears_apology`, `test_gemini_closing_mid_call_tells_caller`; `integration/test_turn_taking.py`: `test_gemini_session_resumes_and_call_continues[…]` |
| PostgreSQL transactions | `integration/test_persistence.py` (8 tests), `integration/test_dispatch.py`: `test_expired_superseded_and_foreign_quotes_are_refused` |
| Redis session management | `integration/test_agent_tools.py`: `test_state_is_isolated_per_call`; `integration/test_voice_webhook.py`; `integration/test_hardening.py`: `test_daily_sms_budget_and_redis_failure` |
| Booking API | `integration/test_dispatch.py`: `test_operator_api`; `integration/test_dashboard.py`: `test_dashboard_endpoints_require_the_operator_token` |
| Dashboard event publishing | `integration/test_dashboard.py`: `test_event_stream_catches_up_from_last_event_id`, `test_event_stream_survives_idle_periods_longer_than_the_redis_timeout`; `integration/test_dispatch.py`: `test_dispatch_lifecycle_history_events_and_listeners` |
| SMS integration with mocks | `integration/test_notifications.py` (9 tests) |
| Multiple simultaneous calls | `integration/test_media_stream.py`: `test_two_simultaneous_calls_are_isolated`, `test_concurrent_call_limit`; `integration/test_persistence.py`: `test_concurrent_duplicate_requests_create_one_booking` |

## 3. Simulated calls with the real model

Each phase from 3 on has a simulator in `docs/build-log/phase_XX_*/` that places a call against the running backend over the real Media Streams WebSocket protocol, with synthetic speech (Windows text-to-speech) as the caller and the real Gemini Live model as the agent. For example:

```bash
backend/.venv/Scripts/python docs/build-log/phase_05_agent_tools/booking_sim.py   # a complete booking by voice
```

### Evaluation

`evaluation/` holds a dataset of 123 structured scenarios (16 categories) and a runner that plays them against the real Gemini Live model and the real tool layer, with a rule-based simulated caller that sends text. After a complete run, `evaluation/publish.py` writes the report to `evaluation/REPORT.md` and the figures shown on the website to `frontend/data/evaluation.json`. It refuses partial runs, so only measured numbers from all scenarios are ever published.

```bash
backend/.venv/Scripts/python evaluation/scenarios.py             # regenerate scenarios.json
backend/.venv/Scripts/python evaluation/eval_runner.py --concurrency 3
backend/.venv/Scripts/python evaluation/eval_runner.py --only emergency,cancellation
backend/.venv/Scripts/python evaluation/eval_runner.py --resume   # continue an interrupted run
backend/.venv/Scripts/python evaluation/publish.py               # write REPORT.md and the website figures
```

It uses a separate database (`rescue_eval`) and Redis database 14, fakes SMS, and cancels its bookings after scoring. Each scenario is one Gemini Live session of up to 18 caller turns; a full run takes over an hour and uses API quota. When Gemini rejects or drops a session, the runner retries the scenario from the start (up to 3 times, after 20, 60 and 120 s) and records every retry.

## 4. Real telephone tests

See [the build log](build-log/PROGRESS.md) for which real-phone tests have been performed. Checklist for a real call:

1. Backend reachable at `PUBLIC_BASE_URL`; `GET /health/ready` returns 200.
2. Twilio number's voice webhook set to `{PUBLIC_BASE_URL}/voice/incoming`.
3. Call the number: hear the AI and simulation disclosure; book a service; interrupt the agent once; hang up.
4. On the dashboard: the call, transcript, tool calls and booking appear live; `/api/analytics` shows the call's latency.
