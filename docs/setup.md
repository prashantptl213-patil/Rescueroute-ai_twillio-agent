# Setup guide

This guide gets a development machine from nothing to a running RescueRoute AI stack, and explains every configuration value.

## Quick path (Docker only)

If you only want to run the app and talk to the agent in the browser, you need Docker Desktop and a Google AI Studio API key; nothing else.

```powershell
./scripts/start.ps1          # macOS / Linux: ./scripts/start.sh
# first run: creates .env and generates DASHBOARD_TOKEN and CALLER_KEY_SECRET
# set GOOGLE_API_KEY in .env, then run the script again
```

Open http://localhost:3000 for the website and browser call, and http://localhost:3000/dashboard for the dashboard. The rest of this guide covers local development without Docker, phone calls through Twilio, and every setting.

## 1. Prerequisites

| Tool | Tested version | Needed for |
|---|---|---|
| Python | 3.12.10 | Backend (3.13+ is not supported yet) |
| Node.js | 22 LTS or newer (tested on 26.12.1) | Frontend |
| Docker Desktop / Engine | 29.8 with Compose v5.5 | PostgreSQL, Redis, full stack |
| ngrok | 3.39 | Public HTTPS/WSS tunnel for Twilio |

## 2. Configure the environment

```bash
cp .env.example .env          # Windows PowerShell: Copy-Item .env.example .env
```

Then fill in the values below. The backend validates everything at startup and refuses to start with malformed values. To check your file without starting the server:

```bash
cd backend
python -m scripts.check_env   # prints variable names only, never values
```

### Where each variable comes from

| Variable | Source | Notes |
|---|---|---|
| `APP_ENV` | You choose | `development`, `test`, `staging`, `production`. In `staging`/`production`, startup fails unless Twilio, Gemini, `PUBLIC_BASE_URL` (https) and `DASHBOARD_TOKEN` are set. |
| `APP_HOST`, `APP_PORT` | You choose | `0.0.0.0:8000` by default. |
| `LOG_LEVEL` | You choose | `DEBUG`, `INFO`, `WARNING`, `ERROR`. Development prints readable lines; other environments print JSON. |
| `GOOGLE_API_KEY` | [Google AI Studio → Get API key](https://aistudio.google.com/apikey) | Server-side only. Never put it in a `NEXT_PUBLIC_` variable. |
| `GEMINI_LIVE_MODEL` | [Gemini models page](https://aistudio.google.com/docs/models) | Default `gemini-4-live` (checked 2026-12-08: the stable Live model with native audio, recommended by Google over `gemini-3.8-live`). Model IDs change; check the page before going live. |
| `GEMINI_VOICE` | [Live API capabilities](https://aistudio.google.com/docs/live-api/capabilities) | Default `Kore`. List all voices with `client.voices.list(type_=["prebuilt"])`. |
| `AI_PROVIDER` | You choose | Model for the copilot and call reviews: `auto` (default: Claude when `ANTHROPIC_API_KEY` is set, otherwise Gemini), `claude`, `gemini` or `off`. Voice calls always use Gemini Live. |
| `ANTHROPIC_API_KEY` | [Claude Console](https://platform.claude.com) → API keys | Optional. Server-side only. |
| `CLAUDE_MODEL`, `GEMINI_TEXT_MODEL` | You choose | Defaults `claude-opus-5-5` and `gemini-3.8-flash`. |
| `ENABLE_CALL_REVIEW`, `ENABLE_COPILOT` | `true` | Turn the AI call reviews and the dashboard copilot on or off. Both need one of the two keys. |
| `COPILOT_MAX_STEPS` | `8` | Most model turns the copilot may take for one request (1–20). |
| `GEMINI_VAD_SILENCE_MS`, `GEMINI_VAD_END_SENSITIVITY` | You choose | Empty by default (Gemini's own voice activity detection). Measured: 500 ms with either sensitivity made the agent talk at ordinary pauses; 700 ms saved about 190 ms of latency. |
| `TWILIO_ACCOUNT_SID` | [Twilio Console](https://console.twilio.com) home page, "Account Info" | Starts with `AC`, 34 characters. |
| `TWILIO_AUTH_TOKEN` | Twilio Console, "Account Info" (click to reveal) | Used to verify that webhooks really come from Twilio. Treat it as a password. |
| `TWILIO_PHONE_NUMBER` | Twilio Console → Phone Numbers → Manage → Active numbers | E.164 format, for example `+15551234567`. |
| `TWILIO_WEBHOOK_SHARED_KEY` | Twilio Console → Webhook Signature Settings | Only if your account signs webhooks with HMAC-SHA256. Without it, Twilio signs with the Auth Token. |
| `VOICE_PIPELINE` | You choose | `media_stream` (default): bridge the call to Gemini Live. `greeting`: the Phase 1 connectivity test (speak, hang up). |
| `MAX_CONCURRENT_CALLS` | `10` | Per backend process. Further callers hear "all lines are busy". |
| `PUBLIC_BASE_URL` | Your tunnel or host (section 4) | HTTPS origin only: no path, no trailing slash. Leading and trailing spaces are stripped. |
| `DASHBOARD_TOKEN` | You generate it (section 3) | At least 32 characters. Protects the dashboard API. |
| `FRONTEND_ORIGIN` | Where the dashboard runs | Allowed CORS origin. Separate several with commas. |
| `POSTGRES_PASSWORD` | You choose | Used by `docker-compose.yml` to create the database. Change it from the default for any shared machine. |
| `DATABASE_URL` | Matches `docker-compose.yml` | Host port **55432** (change with `POSTGRES_HOST_PORT`). `postgresql://` URLs are switched to the `asyncpg` driver automatically. Inside Docker, Compose overrides this with the internal address. |
| `REDIS_URL` | Matches `docker-compose.yml` | Host port **56379** (change with `REDIS_HOST_PORT`; Windows sometimes reserves this port range, see `netsh interface ipv4 show excludedportrange protocol=tcp`). Inside Docker, Compose overrides it. |
| `GEOCODING_BASE_URL` | Default public Nominatim | Respect the [Nominatim usage policy](https://operations.osmfoundation.org/policies/nominatim/): at most 1 request per second, a real User-Agent, results cached. Use a hosted or self-hosted provider for production traffic. |
| `ROUTING_BASE_URL` | Default public OSRM server | Fine for testing; it has no uptime guarantee. |
| `GEOCODING_USER_AGENT` | You choose | Identifies the app to the geocoder. |
| `GEOCODING_COUNTRY_CODES` | `us` | Comma-separated ISO country codes that geocoding results are limited to. |
| `DEMO_REGION_NAME`, `DEMO_REGION_LAT`, `DEMO_REGION_LON`, `DEMO_REGION_RADIUS_KM`, `DEMO_REGION_TIMEZONE` | Springfield, MA | Centre, radius and time zone of the simulated provider network. Pick the area your callers describe. |
| `DEMO_PROVIDER_COUNT` | `120` | Number of synthetic providers (all labelled simulated). |
| `CURRENCY` | `USD` | ISO 4217 code used in quotes. |
| `EMERGENCY_NUMBER` | `911` | The number the agent tells callers to dial in an emergency. It never dials it. |
| `QUOTE_TTL_SECONDS` | `300` | How long a quote can be confirmed and booked. |
| `TOOL_TIMEOUT_SECONDS` | `8` | Default time limit for one tool call. |
| `CALLER_RATE_LIMIT`, `CALLER_RATE_WINDOW_SECONDS` | `6`, `600` | Calls accepted from one phone number per window; extra callers hear a short message with the emergency number. |
| `SERVICE_AREA_MARGIN_KM` | `25` | Places farther than the region radius plus this margin are outside the service area. |
| `ROUTING_TIMEOUT_SECONDS`, `ROUTING_CANDIDATES` | `4`, `10` | OSRM time limit (then estimates for 60 s); nearest eligible providers routed and ranked. |
| `RANKING_WEIGHT_ETA`, `RANKING_WEIGHT_DISTANCE`, `RANKING_WEIGHT_RATING`, `RANKING_WEIGHT_AFFORDABILITY` | `0.40`, `0.25`, `0.20`, `0.15` | Provider ranking weights; normalised to sum to 1. |
| `LOCATION_LINK_TTL_SECONDS` | `900` | How long a GPS location-sharing link works. |
| `DISPATCH_SIMULATION` | `true` | Simulated providers move bookings along ASSIGNED → EN_ROUTE → ARRIVED → IN_PROGRESS → COMPLETED. |
| `DISPATCH_STEP_SECONDS`, `DISPATCH_TIME_SCALE` | `30`, `0.1` | Seconds per non-driving step; driving time = quoted ETA × scale. |
| `CALLER_KEY_SECRET` | `TWILIO_AUTH_TOKEN` | Secret for keyed hashes of caller numbers (rate limits, returning callers). Set it so rotating the Twilio token does not change them. |
| `ALEMBIC_DATABASE_URL` | unset | Optional: run migrations against a different database than `DATABASE_URL`. |
| `TEST_DATABASE_URL` | `postgresql+asyncpg://…/rescue_test` | Database used by the test suite; created and migrated automatically. |
| `DEMO_MODE` | `true` | The agent discloses that providers, prices and dispatch are simulated. |
| `ENABLE_SMS` | `false` | Turn on only when your Twilio number can send SMS and regional rules are met (for example A2P 10DLC registration in the US). |
| `ENABLE_HUMAN_HANDOFF`, `HUMAN_HANDOFF_NUMBER` | You choose | The number calls are transferred to. Required when handoff is enabled. |
| `ENABLE_OUTBOUND_CALLS`, `OUTBOUND_CALL_ALLOWLIST` | `false`, empty | Outbound trigger: the system rings an allowlisted phone and connects it to the agent (`python -m scripts.call_me +91…`). For callers who cannot dial the Twilio number, such as an international call. Only listed numbers (comma-separated E.164) can be rung. On a Twilio trial they must also be verified, and the destination country must be allowed under Voice Geographic Permissions. |
| `ENABLE_WEB_CALLS`, `WEB_CALL_MAX_SECONDS`, `WEB_CALL_RATE_LIMIT` | `true`, `300`, `5` | Browser calls from the landing page: the same agent through the microphone, no phone needed. The time limit is per call; the rate limit is new calls per visitor address per hour. The page must be served from an origin in `FRONTEND_ORIGIN`. |
| `WEB_CALL_ACCESS_CODE` | empty | When set, a visitor must enter this code before a browser call starts. Set one on any public deployment, because every call uses your Gemini quota. |
| `MAX_CALL_DURATION_SECONDS` | `600` | Hard limit per call (30 to 3600). It also limits cost. |
| `CALL_WRAP_UP_SECONDS` | `45` | The agent is asked to summarise and say goodbye this long before the time limit. |
| `INACTIVITY_PROMPT_SECONDS`, `INACTIVITY_MAX_PROMPTS` | `12`, `2` | When neither side speaks for this long the agent checks in; after this many check-ins it says goodbye and the call ends. |
| `SESSION_TTL_SECONDS` | `3600` | How long Redis keeps call session state. |
| `MAX_CALLS_PER_DAY`, `MAX_SMS_PER_DAY` | `200`, `50` | Daily cost budgets (UTC days). Later callers hear "lines busy"; later texts are logged as failed (`daily_limit`). `0` = no limit. |
| `DATA_RETENTION_DAYS` | `30` | Transcripts and personal details from older calls are removed daily. `0` keeps everything (development only). |
| `OPERATOR_AUTH_FAILURE_LIMIT`, `OPERATOR_AUTH_FAILURE_WINDOW_SECONDS` | `20`, `600` | Wrong dashboard tokens allowed per client address and window before 429. |
| `SLOW_QUERY_MS` | `250` | Database statements slower than this are logged (SQL text only). |
| `NEXT_PUBLIC_API_BASE_URL` | Backend URL as seen by the browser | Inlined into the JavaScript bundle **at build time**. Never put secrets here. |

> Use `127.0.0.1`, not `localhost`, in `DATABASE_URL` and `REDIS_URL`. On Windows `localhost` resolves to IPv6 `::1` first; Docker publishes these ports on IPv4 only, so every new connection waits about 2 seconds before falling back (measured: 2064 ms vs 12 ms).
>
> The default ports 55432 and 56379 avoid clashes with other PostgreSQL and Redis installs on the same machine. Both are published on `127.0.0.1` only, so they are never reachable from the network.

## 3. Generate a dashboard token

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

`secrets.token_urlsafe(32)` returns 32 bytes (256 bits) from the operating system's secure random generator, encoded as about 43 URL-safe characters. Paste it into `DASHBOARD_TOKEN`. Do not reuse it elsewhere, and generate a new one if it leaks.

## 4. Why Twilio needs a public HTTPS and WSS endpoint

Twilio's servers, not your phone, call your backend:

1. When someone dials your number, Twilio sends an HTTP `POST` to your **voice webhook** (`https://…/voice/incoming`). Twilio must be able to reach it over the internet, and should use TLS so the call details and the signature are not exposed.
2. The TwiML response contains `<Connect><Stream url="wss://…/ws/media"/>`. Twilio then opens a **WebSocket** to that URL and streams call audio both ways. Media Streams require `wss://` (TLS).

`localhost` cannot be reached from Twilio's cloud. During development, a tunnel gives your laptop a public HTTPS origin that also forwards WebSocket upgrades.

The backend rebuilds the signed URL from `PUBLIC_BASE_URL` (not from the `Host` header), so Twilio signature validation works behind any proxy, as long as `PUBLIC_BASE_URL` exactly matches the URL configured in Twilio.

### Option A: ngrok

```bash
ngrok config add-authtoken <token from https://dashboard.ngrok.com/get-started/your-authtoken>
ngrok http 8000                                    # random URL each run
ngrok http 8000 --url=https://<your-static-domain>  # free accounts get one static domain
```

Copy the `https://…` forwarding URL into `PUBLIC_BASE_URL`, then restart the backend (`docker compose up -d --force-recreate backend`).

**`ERR_NGROK_334` ("endpoint is already online")** means another ngrok agent already holds your static domain. Stop it with `Stop-Process -Name ngrok` (PowerShell) or `pkill ngrok`, or end the session at dashboard.ngrok.com → Agents. **`ERR_NGROK_3200`** means no agent is currently serving the domain.

The ngrok web inspector at http://127.0.0.1:4040 shows each request Twilio makes, which helps debug webhooks.

### Option B: Cloudflare Tunnel

```bash
# Quick tunnel (random *.trycloudflare.com URL, no account needed):
cloudflared tunnel --url http://localhost:8000
```

For a stable hostname, create a named tunnel on a domain you manage in Cloudflare (`cloudflared tunnel create rescueroute`, then route DNS). Cloudflare Tunnel forwards WebSockets by default.

## 5. Run the stack

### Everything in Docker

```bash
docker compose up -d --build
docker compose ps            # all four services should report "healthy"
```

- Backend: http://localhost:8000/health and http://localhost:8000/docs
- Dashboard: http://localhost:3000

### Local development (hot reload)

Start only the data services:

```bash
docker compose up -d postgres redis
```

Backend, Windows PowerShell:

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
uvicorn app.main:create_app --factory --reload --port 8000 --proxy-headers --forwarded-allow-ips '*'
```

Backend, Linux/macOS:

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:create_app --factory --reload --port 8000 --proxy-headers --forwarded-allow-ips '*'
```

If the Docker backend container is running, stop it first (`docker compose stop backend`), because both use port 8000.

Frontend:

```bash
cd frontend
npm install
npm run dev
```

### Database migrations

The Docker backend applies migrations at start-up. When running the backend locally, apply them yourself (with the virtual environment active):

```bash
cd backend
alembic upgrade head      # create or update the schema
alembic current           # show the applied revision
```

The simulated providers (`DEMO_PROVIDER_COUNT`) are generated and stored the first time the backend starts with an empty provider table.

### Redis

Redis needs no setup: the backend creates its keys on demand. To look inside: `docker compose exec redis redis-cli` (database 0; tests use 15).

### Configure Twilio

In the Twilio Console → **Phone Numbers → Manage → Active numbers →** your number → **Voice configuration**:

| Setting | Value |
|---|---|
| A call comes in | Webhook, `{PUBLIC_BASE_URL}/voice/incoming`, HTTP POST |
| Call status changes | `{PUBLIC_BASE_URL}/voice/status`, HTTP POST |

The Media Streams URL is not set in Twilio: the backend returns `wss://…/ws/media` in its TwiML. Each time the tunnel URL changes, update both the webhook and `PUBLIC_BASE_URL`, and restart the backend.

## 6. Verify

```bash
cd backend && python -m pytest -q    # unit + integration tests
../docs/build-log/phase_00_setup/smoke_test.sh  # or smoke_test.ps1 on Windows
```
