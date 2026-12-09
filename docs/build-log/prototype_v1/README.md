# RescueRoute AI v2
Demo only; no actual dispatch. Twilio bidirectional Media Streams → FastAPI → stateful audio codec → Gemini Live → Python tools → PostgreSQL and Redis → Next.js/Leaflet dashboard.

## Phase 0: prerequisites
Python 3.12, Docker Desktop, Node 22 (if running frontend locally), Twilio voice number, Gemini API key, ngrok. Copy `.env.example` to `.env`. Set a supported audio-output Live model from your Google account (no model ID assumed), credentials and strong dashboard token. Set PUBLIC_BASE_URL to the exact public HTTPS origin. Set PHASE=1 initially.

## Phase 1: infrastructure and Twilio
`docker compose up -d postgres redis` then `docker compose up --build backend frontend`. In another terminal run `ngrok http 8000`. Update PUBLIC_BASE_URL and recreate backend (`docker compose up -d --force-recreate backend`). Configure Twilio incoming voice webhook POST https://YOUR-HOST/voice/incoming. Call and hear connection confirmation. Trial restrictions may apply.

## Phase 2: Gemini Live
Set PHASE=2 and recreate backend. Call and speak; verify audio both directions. Model must support native audio and SDK realtime text/audio input. See https://ai.google.dev/gemini-api/docs/live.

## Phase 3: interruptions
Set PHASE=3 and recreate. Interrupt a long reply; Gemini interruption triggers Twilio clear. Check real phone playback.

## Phase 4: tools
Set PHASE=4 and recreate. Confirm safety, request battery assistance, give an exact Springfield Illinois address, hear quote, press 1, then ask to book. Geocoding uses Nominatim; providers and ETAs are synthetic. Redis stores temporary workflow snapshots; PostgreSQL persists idempotent bookings. No session resumption. Set ENABLE_SMS=true only with an SMS-capable number and appropriate consent/compliance. Ask agent to send SMS after booking and consent. SMS submission is not delivery confirmation. Public Nominatim is suitable only for low-volume testing; set a compliant user agent and use a production provider for scale.

## Phase 5: dashboard
Open http://localhost:3000, enter backend URL and dashboard token, click Connect. Bookings/providers refresh every three seconds. Map uses OSM tiles. No live transcript or vehicle tracking. For remote deployment configure FRONTEND_ORIGIN and enter public backend URL. Do not expose token publicly.

## Phase 6: tests/deploy
For local Python: create venv, install requirements, run `python -m pytest -q`. Deploy containers to WebSocket-capable hosting with managed PostgreSQL/Redis, TLS, private DB networking and secrets. Replace development DB password. Test actual calls, concurrent calls, tool failures, interruptions and SMS before submission. No external services were exercised during packaging.

## Phase 7: submission
Publish repo with MIT LICENSE, record <3 minute demo, provide judge-accessible phone number and test instructions. Disclose simulated dispatch.
