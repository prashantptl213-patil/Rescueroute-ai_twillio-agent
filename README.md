# RescueRoute AI

**One phone call. Real assistance. No waiting on hold.**

A real-time voice agent for roadside assistance, built for the Twilio Voice AI Hackathon (Track 1: The Voice AI Agent). A driver calls a normal phone number and talks to an AI agent. The agent checks the driver's safety, works out what help is needed and where, finds a provider, quotes a price and arrival time, and books the job after the driver explicitly confirms. Dispatchers watch it all on a live dashboard.

> **Demo disclosure:** service providers, prices, availability and dispatch are simulated. No real vehicle is sent.

## Architecture

```text
Caller ⇄ Twilio Programmable Voice (bidirectional Media Streams)
        ⇄ FastAPI WebSocket server (call lifecycle, sessions)
        ⇄ Audio bridge: μ-law 8 kHz → PCM 16 kHz in, PCM 24 kHz → μ-law 8 kHz out
        ⇄ Gemini Live API (native audio, function calling)
        ⇄ Tool layer: safety, location, providers, routing, quotes, bookings, notifications
        ⇄ PostgreSQL + Redis
        ⇄ Next.js live dashboard (maps, bookings, calls, analytics)
```

## Status

Built phase by phase; see [PROGRESS.md](PROGRESS.md). **Phase 0 (foundation) is complete.** The voice features are not built yet.

## Quick start

```bash
cp .env.example .env     # fill in credentials; see docs/setup.md
docker compose up -d --build
```

- Backend health: http://localhost:8000/health and http://localhost:8000/health/ready
- API docs: http://localhost:8000/docs
- Dashboard: http://localhost:3000

Full instructions, including local development on Windows and Linux/macOS and the ngrok or Cloudflare tunnel, are in [docs/setup.md](docs/setup.md).

## Repository layout

| Path | Contents |
|---|---|
| `backend/` | FastAPI app (`app/`), tests, scripts, Dockerfile |
| `frontend/` | Next.js dashboard |
| `phases/` | Per-phase guides and smoke tests |
| `docs/` | Setup, architecture, API, testing and deployment docs |
| `data/` | Synthetic providers, pricing rules, evaluation dataset (later phases) |
| `archive/prototype_v1/` | Earlier prototype, kept for reference |

## Tests

```bash
cd backend
python -m pytest -q
```

## License

MIT; see [LICENSE](LICENSE).
