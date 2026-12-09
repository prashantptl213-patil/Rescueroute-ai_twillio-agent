# Phase 1 — Twilio incoming telephone call

**Status: code and mock tests complete; awaiting a real phone call to confirm.**

## 1. Objective
A real call to the Twilio number reaches FastAPI, the request is proven to come from Twilio, and the caller hears a welcome message. No AI is involved yet.

## 2. Why this phase is necessary
Telephony problems (tunnel, webhook URL, signatures, trial restrictions) are easiest to isolate before audio streaming and Gemini are added. Once a call reliably reaches the server and is verified, every later failure is in the voice pipeline itself.

## 3. Architecture
```text
Caller ──► Twilio ──POST (signed)──► ngrok ──► FastAPI /voice/incoming
                                                 ├─ verified_twilio_form: rebuild URL from PUBLIC_BASE_URL,
                                                 │  check X-Twilio-Signature (SHA1 Auth Token or SHA256 shared key),
                                                 │  check AccountSid
                                                 ├─ VoiceWebhook (Pydantic): CallSid, From, To, region…
                                                 ├─ CallLifecycleStore → Redis rr:call:{CallSid} (caller number masked)
                                                 └─ TwiML: disclosure → safety notice → test message → <Hangup/>
Twilio ──POST (signed)──► /voice/status ──► Lua script: status only moves forward; terminal → removed from rr:calls:active
```

## 4. Dependencies
`twilio==9.14.0` (TwiML builder, `RequestValidator`, REST client), `python-multipart` (form parsing), Redis.

## 5. Files
| File | Purpose |
|---|---|
| `backend/app/voice/twilio_webhook.py` | `POST /voice/incoming` (TwiML) and `POST /voice/status` |
| `backend/app/voice/twilio_signature.py` | Signature validation dependency, proxy-safe URL reconstruction, body-size limit |
| `backend/app/voice/call_lifecycle.py` | Redis call state; atomic, order-safe status updates; active-call set with stale pruning |
| `backend/app/schemas/twilio.py` | Validated webhook parameters, status ranking |
| `backend/app/utils/privacy.py` | `mask_phone` for logs and stored state |
| `backend/scripts/twilio_mock_call.py` | Sends correctly signed mock webhooks (local or via tunnel) |
| `backend/scripts/twilio_number.py` | Shows the number's webhook config and account type; `--apply` sets the webhooks |
| `backend/tests/unit/test_twilio_signature.py`, `test_twiml_and_privacy.py`, `tests/integration/test_voice_webhook.py` | Tests |

Also changed: `settings_dependency` now returns the settings the app was created with; error responses include the request ID; log redaction keeps boolean flags.

## 6. Environment
`TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER`, `PUBLIC_BASE_URL` (must exactly match the URL configured in Twilio). Optional: `TWILIO_WEBHOOK_SHARED_KEY`, `VOICE_PIPELINE=greeting`.

## 7. Twilio Console configuration
Either run `python -m scripts.twilio_number --apply` from `backend/`, or by hand:

1. Console → **Phone Numbers → Manage → Active numbers** → click your number.
2. **Voice Configuration**: "Configure with" = *Webhook, TwiML Bin, Function, Studio Flow, Proxy Service*.
3. **A call comes in**: *Webhook*, URL `https://<PUBLIC_BASE_URL host>/voice/incoming`, method **HTTP POST**.
4. **Call status changes**: `https://<PUBLIC_BASE_URL host>/voice/status`, method **HTTP POST**.
5. **Save configuration**.

### Trial account restrictions
- Only **verified caller IDs** can call a trial number: Console → Phone Numbers → Manage → **Verified Caller IDs** → add your mobile number.
- Every call starts with a Twilio trial announcement; the TwiML runs after it, sometimes after a key press.
- Trial accounts can only send SMS to verified numbers (relevant in Phase 9).
- Upgrading the account removes these limits.

## 8–10. Run
```bash
docker compose up -d --build                       # backend, postgres, redis
ngrok http 8000 --url=https://<your-static-domain> # keep it running
cd backend && python -m scripts.twilio_number      # check the webhooks point at the tunnel
```

## 11. Testing
```bash
cd backend && python -m pytest -q                  # 59 tests
bash docs/build-log/phase_01_twilio/smoke_test.sh          # signed mock webhooks, local and via tunnel
```
Then **call the number from a verified phone**.

## 12. Expected output
Mock request:
```text
POST http://localhost:8000/voice/incoming  CallSid=CA…
HTTP 200
<?xml version="1.0" encoding="UTF-8"?><Response><Say language="en-US">Hello, you have reached RescueRoute, an A.I. roadside assistance agent. …</Say>…<Hangup /></Response>
```
Backend log for a real call (`docker compose logs -f backend`):
```text
[info] call.incoming   call_sid=CA… from_number=+9*******1234 direction=inbound status=ringing pipeline=greeting
[info] call.status     call_sid=CA… status=completed duration_seconds=21 applied=True
```
On the phone: the trial notice (trial accounts only), then the welcome, the safety notice, the test message, and the call ends.

## 13. Common errors
| Symptom | Cause and fix |
|---|---|
| Caller hears "an application error has occurred" | Twilio got a non-TwiML or error response. Check the ngrok inspector (http://127.0.0.1:4040) and Console → Monitor → Logs → Errors. |
| Backend logs `twilio.signature.invalid` | `PUBLIC_BASE_URL` differs from the URL in Twilio (check scheme, host, trailing spaces, path), or the wrong `TWILIO_AUTH_TOKEN`. The log shows `signed_url`. |
| 503 `Voice webhooks are not configured` | `TWILIO_AUTH_TOKEN` or `PUBLIC_BASE_URL` is missing. |
| Twilio error 11200 / 502 | The tunnel is down (`ERR_NGROK_3200`) or the backend is not running. |
| Call rejected before any webhook | A trial account and an unverified caller ID. |
| `ERR_NGROK_334` | Another ngrok agent holds the static domain; stop it first. |

## 14. Debugging
- ngrok inspector: http://127.0.0.1:4040 shows each request and response, and can replay them.
- Twilio Console → Monitor → Logs → Calls → a call → Request Inspector.
- `docker compose exec redis redis-cli HGETALL rr:call:<CallSid>` shows the stored lifecycle.

## 15. Acceptance criteria
- [x] `POST /voice/incoming` returns valid TwiML with a welcome message (mock tests)
- [x] Call SID and caller information captured (number masked)
- [x] Status callbacks implemented; out-of-order callbacks cannot move a call backwards
- [x] Twilio signatures validated, including behind the ngrok proxy
- [x] Incoming call lifecycle events handled (Redis state, active-call set)
- [ ] **A real incoming call reaches FastAPI and plays the welcome message**: awaiting a real call

## 16. Actual test results (2026-12-08)
- `pytest`: **59 passed**, 0 failed, 0 skipped, with real Redis and PostgreSQL.
- `smoke_test.sh`: 5 of 5 passed, including signed and forged requests through the public ngrok tunnel.
- Twilio number `+1 413 408 6230` configured with `scripts.twilio_number --apply`. Previous voice URL: `https://demo.twilio.com/welcome/voice/`; previous status callback: none.
- Real telephone call: **not yet performed**.

## 17. Remaining limitations
- Call state lives only in Redis, and expires after `SESSION_TTL_SECONDS`. Phase 6 adds PostgreSQL call records.
- The greeting uses Twilio's built-in `<Say>` voice; Gemini's voice replaces it in Phase 3.
- No per-caller rate limiting yet (Phase 11).

## 18. Next phase
Phase 2: a standalone Gemini Live microphone test, with no Twilio involved.
