# API reference

The backend serves an interactive OpenAPI reference at `/docs` (Swagger UI) and the schema at `/openapi.json`. This page summarises the endpoints and who calls them.

## Authentication

| Caller | Mechanism |
|---|---|
| Twilio (voice, SMS, handoff webhooks) | `X-Twilio-Signature` checked against `PUBLIC_BASE_URL` + path and the auth token (or `TWILIO_WEBHOOK_SHARED_KEY`). Unsigned or wrongly signed requests get 403. |
| Twilio Media Streams (`/ws/media`) | A single-use stream token sent as a TwiML `<Stream>` `<Parameter>` and checked on the `start` message. |
| Operators and the dashboard (`/api/...`) | `Authorization: Bearer <DASHBOARD_TOKEN>`, compared in constant time. No configured token: 503 (the API is off, never open). Wrong token: 401; after `OPERATOR_AUTH_FAILURE_LIMIT` wrong tokens from one address within the window: 429 with `Retry-After`. The right token is always accepted. |
| Callers sharing GPS (`/l/{token}`) | A random link token sent by SMS, valid for `LOCATION_LINK_TTL_SECONDS` and tied to one call. |

## Health

| Method | Path | Response |
|---|---|---|
| GET | `/health` | 200 when the process is up (used by Docker health checks). |
| GET | `/health/ready` | Database and Redis reachability, and whether required configuration is present. 503 when not ready. |

## Twilio webhooks

| Method | Path | Purpose |
|---|---|---|
| POST | `/voice/incoming` | Incoming call. Returns TwiML: `<Connect><Stream>` to the agent, or a short spoken message when the line is busy, the caller is rate-limited or the daily budget is used up. |
| POST | `/voice/status` | Call status callback. Stores the final status and publishes `call.status`. |
| WS | `/ws/media` | Twilio Media Streams: bidirectional μ-law 8 kHz audio. |
| POST | `/voice/handoff-whisper/{token}` | TwiML whispered to the human agent before a transferred call is connected (case summary). |
| POST | `/sms/status` | SMS delivery status callback; updates the notification log. |

## Browser calls (public)

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/api/web-calls/config` | | `enabled`, `access_code_required`, `max_seconds`, `demo_region`, `phone_number` |
| POST | `/api/web-calls` | `{"access_code": "..."}` (only when one is set) | 201 with `call_sid`, a single-use `token`, the WebSocket `path` and `max_seconds`. 404 when `ENABLE_WEB_CALLS` is off; 403 for an origin not in `FRONTEND_ORIGIN` or a wrong code; 429 past `WEB_CALL_RATE_LIMIT`; 503 when Gemini is not configured, the line is at capacity, or the daily call budget is spent. |
| WS | `/ws/web-call` | | The Twilio Media Streams protocol (`connected`, `start` with the token in `customParameters`, `media`, `mark`, `stop`), so the browser runs through the same call bridge as a phone call. The server also sends `transcript`, `progress` (tool running / finished) and a final `ended` event. |

## Operator API (bearer token)

| Method | Path | Query | Returns |
|---|---|---|---|
| GET | `/api/calls` | `limit` (1–200, default 50) | Recent calls: masked caller, status, stage, start/end, active flag |
| GET | `/api/calls/{call_sid}` | | One call with transcript, tool log, service request, quotes, booking, metrics and AI `review` (or `null`) |
| POST | `/api/calls/{call_sid}/review` | | Runs the AI review again and returns it. 404 when the call is not archived or the caller never spoke; 502 when the model fails; 503 without an AI key. |
| POST | `/api/calls/outbound` | body `{"to": "+91…"}` | Rings an allowlisted number and connects it to the agent (202 with the CallSid). 404 when `ENABLE_OUTBOUND_CALLS` is off; 403 for a number not on `OUTBOUND_CALL_ALLOWLIST`; 429 past the per-number limit; 502 if Twilio refuses. Audited. |
| GET | `/api/bookings` | `status`, `limit` | Bookings, newest first |
| GET | `/api/bookings/{reference}` | | One booking with status history |
| POST | `/api/bookings/{reference}/status` | body `{"status": "...", "note": "..."}` | Changes a booking's status. 409 for a transition that is not allowed; 422 when cancelling without a note. Audited as `operator:<name>`. |
| GET | `/api/notifications` | `limit` | SMS log (recipient masked), delivery status, error codes |
| GET | `/api/handoffs` | `limit` | Transfers to a human with their summaries |
| GET | `/api/providers` | | Simulated providers with capacity and availability |
| GET | `/api/analytics` | | Counts by status, stage and category; booking conversion; voice latency (median, p95), interruptions, Gemini connect time; per-tool success rate and duration; AI reviews (count, average quality, sentiment and outcome counts) |
| GET | `/api/ai/status` | | Which text model is configured and whether the copilot and call reviews are on |
| POST | `/api/copilot/messages` | body `{"conversation_id": null, "message": "..."}` | Sends a message to the copilot. Returns `reply`, the `steps` (tools) it ran, an `error` if the model failed, and `pending_action` when it proposes a change. 409 while a change awaits a decision; 503 without an AI key. |
| POST | `/api/copilot/actions/{action_id}` | body `{"conversation_id": "...", "approve": true}` | Approves or rejects the proposed change; the copilot then continues. Approved changes are audited as `copilot:dashboard`. 404 for an unknown conversation or action. |
| DELETE | `/api/copilot/conversations/{id}` | | Forgets a conversation (204). Conversations are kept in memory for 30 minutes. |
| GET | `/api/map` | | Open breakdowns (positions rounded to 3 decimals, about 100 m) and assigned providers |
| GET | `/api/events` | header `Last-Event-ID` (optional) | Server-Sent Events. Each event has an `id` (Redis stream ID) so a reconnecting client receives what it missed. Keep-alive comment every 15 s; `retry: 2000`. |

Booking status values: `REQUESTED`, `QUOTED`, `CONFIRMED`, `ASSIGNED`, `EN_ROUTE`, `ARRIVED`, `IN_PROGRESS`, `COMPLETED`, `CANCELLED`, `FAILED`. Allowed transitions are listed in `backend/app/services/dispatch.py` (`TRANSITIONS`).

Event kinds published to `/api/events` are `call.started`, `call.status`, `call.transcript`, `call.tool`, `call.handoff`, `call.ended`, `location.shared`, `booking.created`, `booking.status`, `notification.sent`, `notification.status` and `call.reviewed`.

### Example

```bash
TOKEN=...   # your DASHBOARD_TOKEN
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/analytics
curl -N -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/events
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"status":"CANCELLED","note":"Caller found help"}' \
     http://localhost:8000/api/bookings/RR-ABC123/status
```

## Location sharing page

| Method | Path | Purpose |
|---|---|---|
| GET | `/l/{token}` | Small page that asks the caller's browser for GPS permission |
| POST | `/l/{token}` | Receives the coordinates; the agent then confirms the location with the caller |
