# Architecture

RescueRoute AI connects a normal phone call to a real-time speech model that can use tools, and shows the work on a live dashboard.

```mermaid
flowchart LR
    caller([Caller's phone]) <-- PSTN --> twilio[Twilio Programmable Voice]
    twilio -- "POST /voice/incoming (signed)" --> api
    twilio <-- "wss /ws/media: μ-law 8 kHz both ways" --> bridge
    twilio -- "POST /voice/status, /sms/status" --> api

    subgraph backend [FastAPI backend]
        api[Webhooks and REST API]
        bridge[Call bridge: audio, turn-taking, timers]
        runner[Tool runner: validation, timeouts, workflow state]
        services[Services: safety, geocoding, routing, matching, quotes, bookings, dispatch, SMS, handoff, retention]
        events[Event publisher]
    end

    bridge <-- "PCM 16 kHz in / 24 kHz out, function calls" --> gemini[Gemini Live API]
    bridge --> runner --> services
    services --> pg[(PostgreSQL)]
    services --> redis[(Redis)]
    services -. geocode .-> nominatim[Nominatim]
    services -. route .-> osrm[OSRM]
    events --> redis
    redis -- "pub/sub + stream" --> sse["GET /api/events (SSE)"]
    sse --> dash[Next.js dashboard]
    dash -- "Bearer token REST" --> api
    api <-- "copilot, call reviews" --> llm[Claude or Gemini text model]
```

## A call, step by step

1. **Webhook.** Twilio posts to `/voice/incoming`. The backend checks the Twilio signature, the daily call budget, the per-caller rate limit and the concurrent-call limit, stores the call (phone number masked and keyed-hashed, never stored in clear), and answers with TwiML `<Connect><Stream url="wss://…/ws/media">` carrying a one-time stream token.
2. **Media stream.** Twilio opens the WebSocket. The bridge validates the token, opens a Gemini Live session with the system instruction and tool declarations, and starts two pumps:
   - caller audio: μ-law 8 kHz → PCM16 → resampled to 16 kHz → Gemini;
   - agent audio: PCM 24 kHz → 8 kHz → μ-law → Twilio, paced in 20 ms frames with marks so playback position is known.
3. **Turn-taking.** When Gemini reports an interruption, the bridge sends Twilio `clear` and drops queued audio. Inactivity check-ins, a wrap-up warning and a hard call-duration limit run as timers.
4. **Tools.** Gemini's function calls go to the tool runner, which validates the arguments (Pydantic), enforces the workflow order (for example: no quote before a confirmed location, no booking without an explicit confirmation of the current quote), applies a timeout and logs the result. Each tool returns facts only, and the agent is instructed to say nothing operational that a tool did not return.
5. **Booking.** `create_booking` runs in one database transaction that re-checks the quote (not expired, matches the confirmation), locks the quote row, takes a provider slot with a conditional update (`current_active_jobs < max_active_jobs`), and is idempotent per call and quote. The dispatch simulator then moves the booking through ASSIGNED → EN_ROUTE → ARRIVED → IN_PROGRESS → COMPLETED.
6. **Notifications.** If SMS is enabled and the caller agreed, confirmations and status updates are sent once each (idempotency key), logged, and counted against a daily budget. Delivery callbacks update the log.
7. **End of call.** The transcript, tool log and metrics move from Redis to PostgreSQL; a `call.ended` event updates the dashboard.

## Components

| Component | Code | Responsibility |
|---|---|---|
| Webhooks | `backend/app/voice/twilio_webhook.py`, `sms_webhook.py`, `handoff.py` | Signature validation, TwiML, call and SMS status, transfer to a human |
| Call bridge | `backend/app/voice/call_bridge.py`, `audio.py`, `gemini_live.py` | Audio conversion, Gemini session, interruptions, timers, latency metrics |
| Agent | `backend/app/agent/` | System instruction, workflow state machine, tool declarations |
| Tools | `backend/app/tools/` | Runner (validation, timeouts, ordering) and executor (calls services) |
| Services | `backend/app/services/` | Safety, geocoding, routing, provider matching, quotes, bookings, dispatch, notifications, retention |
| Storage | `backend/app/database/`, `backend/migrations/` | SQLAlchemy models, repositories, Alembic migrations |
| Events | `backend/app/events/` | Redis pub/sub plus a capped stream for SSE catch-up |
| Operator API | `backend/app/api/` | Bearer-token REST, SSE, health |
| AI | `backend/app/ai/` | Provider layer (Claude or Gemini), operator copilot agent loop, post-call reviews |
| Dashboard | `frontend/` | Next.js: live calls, bookings, map, notifications, handoffs, providers, analytics, AI copilot |

## Design decisions

- **Speech-to-speech model, not a STT → LLM → TTS chain.** One Gemini Live session handles listening, reasoning, tool calls and speaking, which keeps latency low and lets the model hear interruptions directly.
- **The server, not the model, enforces the rules.** The model chooses tools, but the tool runner refuses out-of-order or unconfirmed actions, so a prompt injection cannot create an unauthorised booking.
- **Server-Sent Events for the dashboard** instead of a WebSocket: one-way updates, automatic reconnection, and catch-up through `Last-Event-ID` from a Redis stream.
- **Simulated providers.** Providers, prices, availability and dispatch are synthetic and labelled `simulated` in the database, the API and the agent's speech.
- **A copilot with a human in the loop.** The copilot is an agent loop over the Messages API (Claude) or `generate_content` (Gemini) with seven tools. Read tools run at once; the one write tool (`update_booking_status`) is validated against the booking lifecycle first, then paused until the operator approves it in the dashboard. Tool results, including caller transcripts, are treated as data, and nothing changes without approval even if a transcript contains instructions.
- **Structured call reviews.** After each call is archived, a background task asks the model for a JSON review against a strict schema (summary, outcome, sentiment, quality score, six script checks, issues, follow-up). The result is validated again on the server before it is stored, and a `call.reviewed` event updates the dashboard.
- **Privacy.** Caller numbers are masked for display and stored as keyed hashes for rate limits; logs never contain phone numbers or secrets; transcripts are deleted after `DATA_RETENTION_DAYS`.
