# RescueRoute AI

**A real-time voice AI agent for roadside assistance: it answers the call, checks the driver is safe, finds them on a map, matches a provider, quotes a price and books the job, only after the driver says yes.**

[![CI](https://github.com/prashantptl213-patil/Rescueroute-ai_twillio-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/prashantptl213-patil/Rescueroute-ai_twillio-agent/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Next.js 16](https://img.shields.io/badge/Next.js-16-black?logo=next.js)
![Gemini Live](https://img.shields.io/badge/Gemini-Live%20API-4285F4?logo=google&logoColor=white)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

![RescueRoute AI website](docs/screenshots/landing.png)

A driver talks to the agent either **by phone** (Twilio Voice) or **in the browser** (microphone, no phone needed). Speech goes straight to the Gemini Live speech-to-speech model, so the conversation is natural and the caller can interrupt at any moment. The model decides *what to say*; a server-side tool layer decides *what is allowed*: no quote before a confirmed location, no booking without the caller's explicit yes, no booking twice. Operators watch every call, tool call, booking and simulated dispatch on a live dashboard.

> Providers, prices, availability and dispatch are **simulated**. No real vehicle is sent and no payment is taken; the agent says so on every call.

## Run it locally (about 5 minutes)

You need **Docker Desktop** and a **Google AI Studio API key** ([get one free](https://aistudio.google.com/apikey)). Twilio is optional: the browser call works without it.

```powershell
git clone https://github.com/prashantptl213-patil/Rescueroute-ai_twillio-agent.git
cd Rescueroute-ai_twillio-agent
./scripts/start.ps1            # macOS / Linux: ./scripts/start.sh
```

The first run creates `.env` and generates the local secrets. Open `.env`, set `GOOGLE_API_KEY=...`, and run the script again. Then:

| Open | For |
|---|---|
| http://localhost:3000 | The website. In **Live demo**, press **Start a call** and talk to the agent (headphones recommended). |
| http://localhost:3000/dashboard | The operations dashboard. Sign in with `DASHBOARD_TOKEN` from `.env`. |
| http://localhost:8000/docs | Interactive API reference. |

Stop with `./scripts/start.ps1 -Stop` (or `./scripts/start.sh stop`). Data is kept in Docker volumes.

To take real **phone calls**, add your Twilio credentials and a public HTTPS tunnel: see [docs/setup.md](docs/setup.md). A step-by-step walkthrough of what to say and try is in [docs/demo.md](docs/demo.md).

## What it does

| Capability | How |
|---|---|
| **Natural, interruptible voice** | Twilio Media Streams (μ-law 8 kHz) or browser Web Audio, bridged to Gemini Live native audio. When the caller talks over the agent, queued audio is cleared within a fraction of a second. |
| **Safety first** | Danger signals (traffic, injuries, fire) stop the workflow; the agent tells the caller to get to safety and call 911. |
| **Real location handling** | OpenStreetMap Nominatim geocoding with spoken confirmation, service-area checks, and a GPS-sharing link by SMS when the caller cannot describe the place. |
| **Explainable provider matching** | Filtered by service, opening hours, capacity and radius; ranked by OSRM road ETA, distance, rating and price with configurable weights. |
| **Bookings that cannot happen by accident** | The tool layer enforces the order of the workflow and requires explicit confirmation of the current quote. PostgreSQL row locks and idempotency keys prevent double bookings. |
| **Simulated dispatch** | Each booking moves through *Assigned → En route → Arrived → In progress → Completed*, pushed live to the dashboard. |
| **SMS and human handoff** | Opt-in text confirmations with delivery tracking; warm transfer to a human with a spoken case summary (both off by default). |
| **Returning callers** | Callers can ask about, or cancel, their booking. |
| **Production hardening** | Twilio signature validation, operator token with throttling, per-caller and per-visitor rate limits, daily call and SMS budgets, masked phone numbers, data retention, strict security headers, latency metrics. |

## Screenshots

| Browser call | Live map |
|---|---|
| ![Browser call](docs/screenshots/browser-call.png) | ![Live map](docs/screenshots/dashboard-map.png) |
| **Bookings** | **Analytics** |
| ![Bookings](docs/screenshots/dashboard-bookings.png) | ![Analytics](docs/screenshots/dashboard-analytics.png) |

## Architecture

```mermaid
flowchart LR
    phone([Phone caller]) <--> twilio[Twilio Voice]
    browser([Browser caller]) -- "Web Audio over WSS" --> backend
    twilio -- webhooks --> backend[FastAPI backend]
    twilio <-- "Media Stream (WSS)" --> backend
    backend <-- "audio + function calls" --> gemini[Gemini Live API]
    backend --> pg[(PostgreSQL)]
    backend --> redis[(Redis)]
    backend -. geocoding / routing .-> osm[Nominatim / OSRM]
    backend -- "SSE + REST" --> web[Next.js website and dashboard]
```

The browser speaks the same Media Streams protocol as Twilio (an AudioWorklet encodes μ-law at 8 kHz), so **both channels run through one call bridge**, with the same model, tools and safety rules. Design decisions, the call flow and turn-taking are explained in [docs/architecture.md](docs/architecture.md).

## Tech stack

**Backend:** Python 3.12, FastAPI, asyncio WebSockets, SQLAlchemy 2 (async) and Alembic, PostgreSQL 17, Redis 7, Google GenAI SDK (Gemini Live), Twilio.
**Frontend:** Next.js 16 (App Router, static prerendering), React 19, TypeScript, Tailwind CSS 4, Leaflet and OpenStreetMap, Web Audio AudioWorklets, Server-Sent Events.
**Quality:** pytest (unit and integration tests against real PostgreSQL and Redis), Ruff, ESLint, GitHub Actions, Docker Compose, Render Blueprint.

## Quality

- **253 automated backend tests**, covering audio codecs, turn-taking, tool validation, the booking state machine, concurrency, webhooks, the browser call, security and retention, plus lint, type checks and production builds. They run in CI on every push.
- **Scenario evaluation** against the real model: 123 scripted conversations in 16 categories (corrections, ambiguous places, noise, prompt injection, tool failures, emergencies and more). It measures intent and tool accuracy, booking completion, unauthorised or duplicate bookings, invented prices and response latency. The results are published to `evaluation/REPORT.md` only from a complete run; see [docs/testing.md](docs/testing.md).

```bash
docker compose up -d postgres redis
cd backend && python -m pytest -q && ruff check . && ruff format --check .
cd ../frontend && npm run lint && npx tsc --noEmit && npm run build
```

## Project structure

```
backend/            FastAPI service
  app/agent/        system instructions, workflow state machine
  app/tools/        the agent's tools: safety, location, providers, quotes, bookings, SMS, handoff
  app/voice/        Twilio and browser call bridges, Gemini Live client, audio pipeline, turn-taking
  app/api/          operator REST API, Server-Sent Events, outbound calls
  app/services/     geocoding, routing, matching, dispatch, notifications, retention
  app/database/     SQLAlchemy models and data access
  migrations/       Alembic migrations
  tests/            unit and integration tests
frontend/           Next.js website and operations dashboard
  app/              routes: / (website and browser call), /dashboard
  components/       landing/, web-call/, dashboard/, ui/
  lib/web-call/     browser call client; public/audio/ holds the AudioWorklet codec
evaluation/         scenario dataset, evaluation runner, report publisher
docs/               setup, architecture, API, database, testing, deployment, demo
  build-log/        how the system was built, phase by phase, with test results at each step
scripts/            one-command start for Windows and macOS / Linux
```

## Documentation

| Guide | Contents |
|---|---|
| [docs/setup.md](docs/setup.md) | Full installation, every environment variable, Twilio and tunnel setup |
| [docs/architecture.md](docs/architecture.md) | Components, call flow, design decisions |
| [docs/api.md](docs/api.md) | Webhooks, WebSockets, browser-call and operator APIs, Server-Sent Events |
| [docs/database.md](docs/database.md) | Tables, Redis keys, retention |
| [docs/testing.md](docs/testing.md) | Tests, voice simulators, evaluation |
| [docs/deployment.md](docs/deployment.md) | Public deployment on Render, costs, Twilio configuration |
| [docs/demo.md](docs/demo.md) | What to say and try during a demo |
| [docs/build-log/](docs/build-log/PROGRESS.md) | Phase-by-phase engineering log |

## Known limitations

- Providers, prices and dispatch are simulated; there is no integration with real roadside companies.
- Geocoding and routing use the public Nominatim and OSRM servers, which have usage limits and no uptime guarantee.
- Gemini Live sometimes rejects or drops a session. The bridge resumes a dropped session when Gemini provides a resumption handle; otherwise the caller is told the connection was lost and to call the emergency number if in danger.
- SMS and human handoff are off by default. On a Twilio trial account they reach only verified numbers, and US texting needs A2P 10DLC registration.
- English only; the demo region is Springfield, Massachusetts.

## License

MIT; see [LICENSE](LICENSE).
