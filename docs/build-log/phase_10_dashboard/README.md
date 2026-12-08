# Phase 10 — Next.js live dashboard

**Status: complete (2026-12-08), with documented deviations (section 17).** The dashboard runs in Docker against the real backend. A simulated phone call made with the real Gemini API showed up live: the call, the booking, the simulator's status changes and the map position, all without a page refresh.

## 1. Objective
Build an operations dashboard for dispatchers and hackathon judges. It shows live calls and transcripts, a dispatch map, bookings with operator actions, providers, SMS, handoffs and analytics, all from backend data and all updated in real time.

## 2. Why this phase is necessary
Phases 1–9 produced calls, bookings, texts and handoffs, but the only ways to see them were logs, SQL or curl. Operators need one screen, and they need to be able to act on a booking from it. Judges need to see what the agent is doing while a call is in progress.

## 3. Architecture
```text
Gemini/Twilio bridge, tools, dispatch, notifications, webhooks
   └► EventPublisher.publish(type, …) ─► Redis pub/sub rr:events  +  stream rr:events:stream (≈2000 kept)

Browser (Next.js 16, client component)                       FastAPI (Bearer DASHBOARD_TOKEN on every route)
  token entered once, kept in memory only
  GET /api/calls · /api/calls/{sid} · /api/bookings · /api/bookings/{ref}
      /api/notifications · /api/handoffs · /api/providers · /api/map · /api/analytics   ◄── PostgreSQL + Redis lifecycle
  POST /api/bookings/{ref}/status (Phase 8)                                          ──► DispatchService
  GET /api/events  (Server-Sent Events over fetch, so the token goes in a header)
      XREAD rr:events:stream, 2 s blocks, keep-alive every 15 s, "retry: 2000"
      every event has  id: <stream id>
      reconnect ─► Last-Event-ID: <last id> ─► server replays everything missed, then continues live
  events ─► list reload (debounced to 1 per second) / open call transcript / open booking
Map: React Leaflet + OpenStreetMap tiles, loaded with next/dynamic { ssr: false }
```

## 4. Dependencies
- Frontend: `leaflet` 1.9.4, `react-leaflet` 5.0.0, `@types/leaflet` 1.9.23 (pinned exactly).
- No new backend dependencies.

## 5. Files
| File | Purpose |
|---|---|
| `backend/app/api/dashboard.py` | Calls, call detail with transcript, notifications, handoffs, providers, map, analytics; SSE `/api/events` with catch-up |
| `backend/app/main.py` | CORS allows the `Last-Event-ID` header (needed for catch-up from the browser) |
| `backend/app/voice/twilio_webhook.py` | Publishes `call.status`; stores Twilio's final call status on the archived call |
| `backend/app/voice/call_bridge.py` | Publishes `call.transcript` per utterance |
| `frontend/components/operations-dashboard.tsx` | The dashboard: token connect, live stream, nine tabs, operator status changes |
| `frontend/components/live-map.tsx` | Leaflet map: providers, active jobs, connector lines, popups, viewport fitting |
| `frontend/app/page.tsx` | Renders the dashboard |
| `backend/tests/integration/test_dashboard.py` | 7 new tests |
| `docs/build-log/phase_10_dashboard/screenshots/` | Screenshots from the real run (masked numbers only) |

The first versions of `dashboard.py`, `operations-dashboard.tsx` and the two event publications were already in the working tree when this phase started. They were reviewed, fixed and extended here (section 16).

## 6. Configuration
| Variable | Default | Purpose |
|---|---|---|
| `DASHBOARD_TOKEN` | — | Operator bearer token (≥ 32 characters). Without it, every dashboard route answers 503. |
| `FRONTEND_ORIGIN` | `http://localhost:3000` | CORS origin(s) for the dashboard |
| `NEXT_PUBLIC_API_BASE_URL` | `http://localhost:8000` | Backend URL, baked into the browser bundle at build time |

## 7. Pages
| Tab | Shows |
|---|---|
| Overview | Active calls, active and completed bookings, available providers, total calls, booking conversion, median response latency, SMS and handoffs; recent calls; live activity feed; system health |
| Calls | Every call (masked number, SID, start, status: active / ended / Twilio's final status); transcript of the selected call, refreshed live |
| Map | Active jobs only: breakdown position (red, rounded to about 100 m), assigned provider (orange), dashed connector, other providers (grey, faded when unavailable). Legend, tooltips, popups, zoom, automatic fitting. |
| Bookings | Reference, service, provider, price, status; history; operator status change (allowed transitions only, reason required to cancel) |
| Providers | Code, name, rating, jobs/capacity, radius, services, status (all simulated) |
| SMS | Notification log with status and Twilio error code |
| Handoffs | Handoff summaries from the audit log |
| Analytics | Calls, bookings, handoffs; response latency (median, p95); first agent audio; interruptions per call; completion rate; breakdowns by status, service and end reason; tool executions (count, failures, average ms) |
| System | Phase 0 health panel |

The breakdown positions on the map come only from bookings, and a booking is made only after the caller confirmed the location (Phase 7). Unconfirmed locations are never drawn.

## 8. Live events (current names)
`call.started`, `call.transcript`, `call.tool` (per tool execution with status and duration), `call.status`, `call.handoff`, `call.ended`, `location.shared`, `booking.created`, `booking.status`, `notification.sent`, `notification.status`.

## 9–10. Run
```bash
docker compose up -d --build backend frontend
# open http://localhost:3000 and paste DASHBOARD_TOKEN from .env
backend/.venv/Scripts/python docs/build-log/phase_05_agent_tools/booking_sim.py   # watch it arrive live
```

## 11. Testing
- `cd backend && .venv/Scripts/python -m pytest -q`. The new tests cover:
  - every dashboard route returns 401 without the token
  - calls, call detail (404 unknown, 422 malformed), notifications and handoffs; no raw phone number anywhere
  - providers, analytics and map, with the breakdown rounded
  - SSE catch-up from `Last-Event-ID`
  - an idle stream outliving the Redis socket timeout (regression)
  - the CORS preflight allows `Last-Event-ID`
  - Twilio's final status is stored, and archived calls are not counted as active
- `cd frontend && npx tsc --noEmit && npx eslint components app && npx next build`.
- In a browser: headless Chrome driven over the DevTools protocol connected with the token, opened every tab and saved screenshots. It also checked for console errors, live status, map tiles and markers.

## 12. Expected output (actual run)
See section 16 and `screenshots/`.

## 13. Common errors
| Symptom | Cause | Fix |
|---|---|---|
| "Request failed (503)" on connect | `DASHBOARD_TOKEN` not set in the backend | Set it and restart the backend |
| 401 on connect | Wrong token | Paste the token from `.env` |
| Status stays "Reconnecting" | Backend down, or `FRONTEND_ORIGIN` does not match the page origin (CORS) | Check `docker compose ps` and `FRONTEND_ORIGIN` |
| Map is blank grey | No internet access to `tile.openstreetmap.org` | Markers still show; tiles need internet |
| Calls show "ended" rather than "completed" | Twilio's final status callback did not arrive (always the case for simulated calls) | Expected |

## 14. Debugging
- Browser dev tools → Network → `events`: the response streams `id:` / `data:` blocks, with a `: keepalive` comment every 15 s.
- `redis-cli XREVRANGE rr:events:stream + - COUNT 5` shows the latest events.
- Backend log `dashboard.events_read_failed` means a Redis read failed. The stream closes, and the browser reconnects and catches up.

## 15. Acceptance criteria
| Criterion | Result |
|---|---|
| Dashboard data comes from the backend, not hard-coded values | ✅ every figure comes from `/api/*` |
| New calls, bookings and status changes appear without a manual refresh | ✅ measured live (section 16) |
| Map with React Leaflet + OpenStreetMap, legend, popups, zoom, fitting | ✅ |
| Operators can update booking status | ✅ allowed transitions only; reason required to cancel |
| Reconnection and state refresh after missed events | ✅ `Last-Event-ID` replay (tested), plus a full reload every 30 s |
| Loading, empty and error states | ✅ |

## 16. Actual test results (2026-12-08)
- `pytest`: **223 passed**, 0 failed, 0 skipped (68 s). `ruff check` and `ruff format --check` are clean. `tsc`, `eslint` and `next build` are clean.
- **Bugs found and fixed in the pre-existing dashboard code:**
  1. **The live stream dropped every ~3.5 s.** It used a 15 s blocking `XREAD` on the shared Redis client, whose socket timeout is 3 s, so every idle read raised `TimeoutError`. A live check counted 56 reconnects in 4 minutes; no events were lost, but only because the catch-up worked. The read now blocks 2 s and sends a keep-alive every 15 s. After the fix, one connection stayed open for 90 s and delivered ARRIVED → IN_PROGRESS → COMPLETED. A regression test fails with the old value.
  2. **Catch-up was blocked by CORS.** The browser could not send `Last-Event-ID`, because CORS did not allow it.
  3. **TypeScript error.** `load(token)` was called on a function that takes no arguments.
  4. **The stream restarted on every selection.** Selecting a call or booking tore down and reopened the stream, because the selections were effect dependencies.
  5. **Too many reloads.** Every event, including each transcript line, reloaded four lists; these reloads are now debounced.
  6. **Wrong call status.** Ended calls showed as "active" (simulated calls never receive Twilio's final callback) and as "ringing". Twilio's final status is now stored; archived calls are not active and are labelled "ended".
- **Live end-to-end run:**
  - `booking_sim.py` (real Gemini) made booking **RR-82NBHS**.
  - Over the stream: `call.started`, 15 `call.transcript`, 9 `call.tool`, `booking.created`, `call.ended`, then `booking.status` ASSIGNED (+32 s) and EN_ROUTE (+30 s).
  - `/api/map` listed the job with its breakdown position.
  - A second booking showed on the map with its provider, connector line and viewport fitting (`screenshots/dashboard-map.png`).
- Headless Chrome: all tabs rendered, the "Live" status was shown, the map had 18 tiles and 122 markers, and there were **no console errors**.
- Measured from stored call metrics (10 simulated calls): median response latency 2378 ms, p95 3549 ms, first agent audio 1978 ms.

## 17. Remaining limitations and deviations from the specification
- **SSE instead of WebSocket.** The dashboard only receives, so Server-Sent Events over `fetch` (with the token in a header, not in the URL) give the same live updates. Redis stream IDs give free catch-up after a reconnect.
- **Event names differ from the spec's list.** `call.transcript` (spec: `call.transcript.updated`), `call.tool` with a status (spec: `tool.completed` / `tool.failed`), `booking.status` (spec: `booking.updated`), `notification.sent` / `notification.status` (spec: `notification.updated`). There is no `tool.started`, `call.interrupted` or `quote.created` event yet. Interruptions are counted per call in Analytics.
- **Layout.** Tabs, not a collapsible sidebar. Dark and light themes follow the operating system setting; there is no toggle.
- **Map lines.** Straight connectors, not driving routes. The quoted ETA comes from OSRM at quote time (Phase 7).
- **Token handling.** The token is kept in page memory only: a page reload asks for it again. There is one shared operator token; per-operator accounts come in Phase 11.
- The Calls tab shows the transcript as text and does not separate tool or interruption events per call; those appear in the activity feed and in Analytics.

## 18. Next phase
Phase 11 — Security, reliability and production hardening.
