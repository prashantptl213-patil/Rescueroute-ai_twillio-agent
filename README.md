# RescueRoute AI

**One phone call. Real assistance. No waiting on hold.**

A real-time voice agent for roadside assistance, built for the Twilio Voice AI Hackathon (Track 1: The Voice AI Agent). A driver calls an ordinary phone number and talks to an AI agent. The agent checks that the driver is safe, works out what help is needed and where, finds a provider, quotes a price and arrival time, and books the job only after the driver explicitly agrees. Operators watch every call, booking and simulated dispatch on a live dashboard.

> **Disclosure:** roadside providers, prices, availability and dispatch are **simulated**. No real vehicle is sent and no payment is taken. The agent tells every caller that it is an AI and that providers are simulated.

![Dashboard overview](phases/phase_10_dashboard/screenshots/dashboard-overview.png)

## Features

- **Natural phone conversation.** Twilio Media Streams carry the call audio to the Gemini Live API (native audio). The caller can interrupt at any time; the agent stops talking and listens.
- **Safety first.** The agent asks whether the caller is safe before anything else, and in danger tells them to call the emergency number (911 by default).
- **Real location handling.** Places are geocoded with OpenStreetMap Nominatim and confirmed with the caller; if the caller cannot describe the place, the agent can text a link that shares GPS position from the browser.
- **Provider matching.** Providers are filtered by service, hours, capacity and radius, routed with OSRM, and ranked by ETA, distance, rating and price (configurable weights).
- **Bookings that cannot happen by accident.** The server, not the model, enforces the order: no quote before a confirmed location, no booking without the caller's explicit confirmation of the current quote, one booking per quote (idempotent).
- **Simulated dispatch** moves each booking through ASSIGNED → EN ROUTE → ARRIVED → IN PROGRESS → COMPLETED.
- **SMS** confirmations and status updates (optional, opt-in by the caller) and **transfer to a human** with a whispered case summary (optional).
- **Returning callers** can ask about or cancel their booking.
- **Live dashboard** (Next.js): live calls with transcripts and tool calls, bookings, map, notifications, handoffs, providers and analytics, pushed by Server-Sent Events.
- **Hardening:** Twilio signature checks, operator token with throttling, per-caller rate limits, daily call and SMS budgets, masked phone numbers, data retention, security headers, latency metrics.

## Architecture

```mermaid
flowchart LR
    caller([Caller]) <--> twilio[Twilio Voice]
    twilio -- webhooks --> backend[FastAPI backend]
    twilio <-- "Media Stream (WSS)" --> backend
    backend <-- "audio + function calls" --> gemini[Gemini Live API]
    backend --> pg[(PostgreSQL)]
    backend --> redis[(Redis)]
    backend -. geocoding / routing .-> osm[Nominatim / OSRM]
    backend -- "SSE + REST" --> dashboard[Next.js dashboard]
```

Details: [docs/architecture.md](docs/architecture.md).

## Evaluation results

<!-- EVAL_SUMMARY -->

## Quick start

Requirements: Docker, a Twilio account with a voice number, a Google AI Studio API key, and a public HTTPS tunnel (ngrok or Cloudflare) for local use.

```bash
cp .env.example .env            # PowerShell: Copy-Item .env.example .env
# fill in GOOGLE_API_KEY, TWILIO_*, PUBLIC_BASE_URL, DASHBOARD_TOKEN (see docs/setup.md)
docker compose up -d --build
docker compose ps               # postgres, redis, backend, frontend: healthy
```

- Backend: http://localhost:8000/health, API reference at http://localhost:8000/docs
- Dashboard: http://localhost:3000 (paste your `DASHBOARD_TOKEN`)
- Point your Twilio number's voice webhook at `https://<your tunnel>/voice/incoming` and call it.

## Documentation

| Guide | Contents |
|---|---|
| [docs/setup.md](docs/setup.md) | Installation on Windows PowerShell and Linux/macOS, every environment variable, ngrok/Cloudflare, migrations, Twilio webhook configuration |
| [docs/architecture.md](docs/architecture.md) | Components, call flow, design decisions |
| [docs/api.md](docs/api.md) | Webhooks, WebSocket, operator REST API, Server-Sent Events |
| [docs/database.md](docs/database.md) | Tables, relationships, Redis keys, retention |
| [docs/testing.md](docs/testing.md) | Unit and integration tests, simulators, evaluation |
| [docs/deployment.md](docs/deployment.md) | Public deployment (Render Blueprint), Twilio configuration, costs |
| [docs/demo.md](docs/demo.md) | Judge testing instructions and demo video script |
| [SUBMISSION.md](SUBMISSION.md) | Hackathon submission summary |
| [PROGRESS.md](PROGRESS.md) | Phase-by-phase build log with verified results |
| `phases/phase_XX_*/README.md` | What each build phase added, how it was tested, and its limitations |

## Screenshots

| Calls | Bookings |
|---|---|
| ![Calls](phases/phase_10_dashboard/screenshots/dashboard-calls.png) | ![Bookings](phases/phase_10_dashboard/screenshots/dashboard-bookings.png) |
| **Map** | **Analytics** |
| ![Map](phases/phase_10_dashboard/screenshots/dashboard-map.png) | ![Analytics](phases/phase_10_dashboard/screenshots/dashboard-analytics.png) |

## Tests

```bash
docker compose up -d postgres redis
cd backend
python -m pytest -q          # unit + integration tests against real PostgreSQL and Redis
ruff check . && ruff format --check .
cd ../frontend && npm run lint && npx tsc --noEmit && npm run build
```

GitHub Actions runs the same checks and builds both Docker images on every push and pull request ([.github/workflows/ci.yml](.github/workflows/ci.yml)). The evaluation with the real Gemini model is run by hand: see [docs/testing.md](docs/testing.md).

## Repository layout

| Path | Contents |
|---|---|
| `backend/` | FastAPI app (`app/`), Alembic migrations, tests, Dockerfile |
| `frontend/` | Next.js dashboard, Dockerfile |
| `phases/` | Per-phase guides, simulators and the evaluation dataset and runner |
| `docs/` | Setup, architecture, API, database, testing, deployment and demo guides |
| `render.yaml` | Render Blueprint for public deployment |

## Known limitations

- Providers, prices and dispatch are simulated; there is no integration with real roadside companies.
- Tested end to end with simulated calls (synthetic speech and text through the real Gemini Live model). <!-- PHONE_STATUS -->
- SMS and transfer to a human are implemented and tested with mocks but disabled by default; on a Twilio trial account they reach only verified numbers, and US texting needs A2P 10DLC registration.
- Geocoding and routing use the public Nominatim and OSRM demo servers, which have usage limits and no uptime guarantee.
- Gemini Live occasionally rejects or drops a session (observed during evaluation). A dropped session is resumed when Gemini provides a resumption handle; otherwise the caller hears that the connection was lost, is told to call the emergency number if in danger, and has to call again.
- English only; the demo region is Springfield, Massachusetts.

## License

MIT; see [LICENSE](LICENSE).
