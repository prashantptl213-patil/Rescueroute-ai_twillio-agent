# Phase 9 — SMS notifications and human handoff

**Status: implemented and tested with fakes and the real HTTP and database stack (2026-12-08). No real text has been sent and no real transfer has been made yet.** SMS stays disabled by default (`ENABLE_SMS=false`), and the Twilio account is a trial. Sending a text or transferring a call reaches a real phone, so those steps are left to the account owner (section 15).

## 1. Objective
Confirm bookings and status changes by text, with consent and delivery tracking. When the caller needs a person, hand them over with a summary.

## 2. Why this phase is necessary
Until now, the SMS tool answered "not available yet", the location link could not be logged or deduplicated, and a transferred caller arrived with no context. The human who answered had to start from scratch.

## 3. Architecture
```text
send_sms_confirmation / send_location_link / dispatch status change
   └► NotificationService.send(kind, call_sid, body, idempotency_key)
        1. INSERT notifications (pending) ON CONFLICT (idempotency_key) DO NOTHING  ─► duplicate? return, send nothing
        2. TwilioSmsSender: number read from Twilio's call record ─► messages.create(status_callback=/sms/status)
        3. row → queued (message SID) | failed (error code)          ─► event notification.sent
Twilio ─► POST /sms/status (signed) ─► status only moves forward: queued → sent → delivered | undelivered | failed
                                                                     ─► event notification.status

DispatchService listener notify_status: booking.sms_updates? and status ∈ {EN_ROUTE, ARRIVED, COMPLETED,
   CANCELLED, FAILED} ─► one text per status (key sms:<status>:<reference>)

request_human_handoff(reason) ─► agent says one sentence ─► stream ends ─► prepare_handoff:
   summary from CallState (service, safety, problem, vehicle, location, booking, reason; never the plate)
   ─► Redis rr:handoff:<token> (10 min) ─► event call.handoff ─► audit_logs call.handoff
   ─► REST redirect: <Say>Connecting you…</Say><Dial><Number url=/voice/handoff-whisper/<token>>HUMAN</Number></Dial>
      human answers ─► Twilio fetches the whisper (signed) ─► hears the summary ─► connected to the caller
      no answer ─► "Sorry, we could not reach a person… emergency number… Goodbye."
```

## 4. Dependencies
None new. The `twilio` SDK was already installed.

## 5. Files
| File | Purpose |
|---|---|
| `backend/app/services/notifications.py` | `NotificationService` (log, idempotency, Twilio status mapping, forward-only callbacks), message texts, status listener |
| `backend/app/services/sms.py` | Twilio sender with a per-message status callback (Phase 7) |
| `backend/app/voice/sms_webhook.py` | `POST /sms/status` (Twilio signature required) |
| `backend/app/voice/handoff.py` | Summary, whisper storage, `POST /voice/handoff-whisper/{token}` (signed) |
| `backend/app/voice/twiml.py`, `twilio_stream.py` | `<Dial><Number url=whisper>`; `prepare_handoff` (whisper, event, audit) |
| `backend/app/database/repositories/audit.py` | Stand-alone audit entries |
| `backend/app/tools/definitions.py` | Real `send_sms_confirmation`; logged `send_location_link`; handoff reason |
| `backend/migrations/versions/20261208_2c1f3e7eb40c_…py` | `bookings.sms_updates` |
| `backend/tests/integration/test_notifications.py` | 9 new tests |

## 6. Configuration
| Variable | Default | Purpose |
|---|---|---|
| `ENABLE_SMS` | `false` | Turn on only when the number can send SMS and regional rules are met (US: A2P 10DLC or toll-free verification). Trial accounts can text verified numbers only. |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER`, `PUBLIC_BASE_URL` | — | Required for SMS. The status callback is `PUBLIC_BASE_URL/sms/status`, set on each message, so nothing needs configuring in the Twilio console. |
| `ENABLE_HUMAN_HANDOFF`, `HUMAN_HANDOFF_NUMBER` | `false`, — | The transfer target (E.164). A trial account can only dial verified numbers. |

## 7. Message texts (each ends with "Demo: simulated service. Reply STOP to opt out.")
- **Confirmation:** "RescueRoute: booking RR-7KQ2MX confirmed. Flat tyre by Valley Roadside (simulated). Estimated price 95 USD, estimated arrival about 28 min."
- **Status updates:** "on the way", "arrived", "complete", "cancelled", "could not complete".
- **Location link:** one-time URL (Phase 7).

## 8. Rules
- **Consent:** the caller's own transcribed "yes" after the booking (or after the link offer) is required. The model's claim is not enough. Accepting the confirmation text also opts the caller in to status updates.
- **No false delivery claims:** tools return `delivery_confirmed: false` unless Twilio has reported `delivered`, and the agent is told not to say "delivered".
- **No duplicate texts:** one unique idempotency key per message, plus the executor's side-effect cache.
- **Failures are isolated:** a failed text is recorded with Twilio's error code and never changes or recreates a booking (tested).
- **Handoff:** never claims emergency services were contacted. When handoff is unavailable, the agent says so, keeps helping and gives the emergency number.

## 9–10. Run
```bash
docker compose up -d --build backend     # applies migration 2c1f3e7eb40c
```
To test with real Twilio (owner's own phone, verified on the trial account):
1. Set `ENABLE_SMS=true` and, for handoff, `ENABLE_HUMAN_HANDOFF=true` and `HUMAN_HANDOFF_NUMBER`.
2. Restart the backend.
3. Call +1 413 408 6230. Make a booking, say "yes" to a text, then ask for a person.
4. `select kind,status,error_code from notifications order by created_at desc;`

## 11. Testing
`cd backend && .venv/Scripts/python -m pytest -q` covers:
- send, duplicate and delivered paths; out-of-order callbacks; unknown message SIDs
- failure and SMS-disabled paths with the booking untouched
- status texts only for callers who opted in, once per status
- the confirmation tool's consent check and side-effect replay
- the webhook signature (403 unsigned, 204 signed)
- summary contents (no plate number), whisper TwiML and signature, the audit row
- handoff available and unavailable

## 12. Expected output (actual run)
See section 16.

## 13. Common errors
| Symptom | Cause | Fix |
|---|---|---|
| `notifications.status = failed`, `error_code = 21608` | Trial account, unverified recipient | Verify the number or upgrade the account |
| `error_code = 30034` | US A2P 10DLC registration missing | Register the brand and campaign, or use a toll-free verified number |
| Status stays `queued` | Status callback not reachable | Check `PUBLIC_BASE_URL` and the tunnel; look for 403 responses in the Twilio debugger |
| Transfer rings out | Handoff number not answering, or unverified on a trial account | The caller hears the fallback message |

## 14. Debugging
- Look for `sms.sent`, `sms.send_failed`, `sms.status`, `stream.handoff transferred=…` and `handoff.whisper_played found=…` in the logs.
- `select * from audit_logs where action='call.handoff' order by created_at desc limit 3;`

## 15. Acceptance criteria
| Criterion | Result |
|---|---|
| Consented SMS requests are submitted successfully | ✅ with a fake sender; ⏳ real Twilio send not yet run (SMS disabled, trial account) |
| Notification status is recorded | ✅ log row on every send, forward-only callback updates (signed webhook tested) |
| Failed notifications do not create duplicate bookings | ✅ tested |
| Human handoff works when configured | ✅ TwiML, whisper and record tested; ⏳ real transfer needs a verified handoff number |
| SMS disabled by default | ✅ |

## 16. Actual test results (2026-12-08)
- `pytest`: **216 passed**, 0 failed, 0 skipped (61 s). `ruff check` and `ruff format --check` are clean.
- Two real bugs were found by the new tests and fixed:
  - Notification events used a `kind=` field that clashed with `EventPublisher.publish(kind, …)`, so every notification event would have raised an error.
  - The handoff summary referenced a non-existent safety status.
- Container: the database is at head `2c1f3e7eb40c` and the backend starts. `POST /sms/status` and `POST /voice/handoff-whisper/{token}` answer **403** without a Twilio signature.

## 17. Remaining limitations
- There is no live end-to-end run with real SMS or a real transfer (see above).
- Opt-out (STOP) is handled by Twilio's default opt-out handling. The app does not keep its own suppression list.
- The whisper is spoken by Twilio's text-to-speech, and the summary is in English only.

## 18. Next phase
Phase 10 — Next.js live dashboard: calls, transcripts, bookings, notifications and handoffs live from the Redis event stream, with operator actions through the Phase 8 API.
