# Deployment

Twilio needs a public HTTPS URL for webhooks and a WSS URL for Media Streams that stays connected for the whole call. Any host that supports long-lived WebSocket connections works. This guide uses **Render** with the Blueprint in [`render.yaml`](../render.yaml); the same steps apply to Fly.io, Railway or a VM running `docker compose`.

> **Status:** the Blueprint has not been deployed yet: it needs the repository owner's Render account. Everything it runs (the two Dockerfiles, migrations at start-up, health checks) is verified locally with Docker Compose. Check Render's current plan names and prices before you apply it.

## 1. What runs where

| Piece | Render resource | Notes |
|---|---|---|
| Backend (FastAPI, WebSockets) | Web Service, Docker, `backend/Dockerfile` | Needs an always-on instance: a sleeping free instance cannot answer Twilio within its timeout. Runs `alembic upgrade head` on start. |
| Dashboard (Next.js) | Web Service, Docker, `frontend/Dockerfile` | `NEXT_PUBLIC_API_BASE_URL` is set at build time. |
| PostgreSQL | Render Postgres | `DATABASE_URL` is wired from the database; `postgresql://` is switched to asyncpg automatically. |
| Redis | Render Key Value (Redis-compatible) | `REDIS_URL` is wired from the instance. Use the `noeviction` policy: quotes, budgets and rate limits must not be evicted. |

Run **one backend instance**. Calls are spread across instances correctly (state is in Redis), but `MAX_CONCURRENT_CALLS` is counted per process, and one instance is enough for a demo.

## 2. Deploy the Blueprint

1. Push the repository to GitHub.
2. In Render: **New → Blueprint**, pick the repository. Render reads `render.yaml` and lists four resources.
3. Fill in the secrets it asks for (`sync: false` in the file). Leave the others as they are.

| Variable | Value |
|---|---|
| `GOOGLE_API_KEY` | From Google AI Studio |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER` | From the Twilio Console |
| `DASHBOARD_TOKEN` | `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `CALLER_KEY_SECRET` | Another random value of the same kind |
| `PUBLIC_BASE_URL` | The backend's URL, for example `https://rescueroute-backend.onrender.com` (no trailing slash) |
| `FRONTEND_ORIGIN` | The website's URL, for example `https://rescueroute-dashboard.onrender.com`. Browser calls are accepted only from this origin. |
| `WEB_CALL_ACCESS_CODE` | Recommended on a public site: visitors must enter it before a browser call, so strangers cannot spend your Gemini quota. Share it with the people you want to try the demo. |
| `NEXT_PUBLIC_API_BASE_URL` (dashboard) | Same as `PUBLIC_BASE_URL` |

Service URLs are known only after the first deploy. If you did not know them in advance, set `PUBLIC_BASE_URL`, `FRONTEND_ORIGIN` and `NEXT_PUBLIC_API_BASE_URL` afterwards, then redeploy both services (the dashboard needs a rebuild because the URL is compiled into it).

4. Wait for both services to show **Live**, then check:

```bash
curl https://<backend>/health          # 200
curl https://<backend>/health/ready    # 200 with database and redis "ok"
```

`APP_ENV=production` makes the backend refuse to start if Twilio, Gemini, `PUBLIC_BASE_URL` (https) or `DASHBOARD_TOKEN` is missing, so a misconfigured deploy fails visibly instead of answering calls badly.

## 3. Connect Twilio

In the Twilio Console → **Phone Numbers → Manage → Active numbers →** your number → **Voice configuration**:

| Setting | Value |
|---|---|
| A call comes in | Webhook, `https://<backend>/voice/incoming`, HTTP POST |
| Call status changes | `https://<backend>/voice/status`, HTTP POST |

Save. The Media Streams URL (`wss://<backend>/ws/media`) is not configured in Twilio: the backend puts it in its TwiML answer, built from `PUBLIC_BASE_URL`.

Webhook signatures are checked against `PUBLIC_BASE_URL` + the path, so `PUBLIC_BASE_URL` must be exactly the origin Twilio calls.

If SMS is enabled (`ENABLE_SMS=true`), delivery callbacks go to `https://<backend>/sms/status`; the backend sets this per message, so nothing needs configuring in Twilio. US numbers need A2P 10DLC registration before carriers deliver texts.

## 4. Verify the deployment

1. Call the Twilio number. The agent says it is an AI assistant and that providers are simulated.
2. Open the dashboard URL, paste the `DASHBOARD_TOKEN`, and watch the call appear under **Live calls** with the transcript.
3. Complete a booking; it appears under **Bookings** and on the map, and the dispatch simulation moves it to `COMPLETED`.
4. Switch your laptop off and call again: everything runs on the hosting platform.

## 5. Costs and limits

| Control | Default | Effect |
|---|---|---|
| `MAX_CALLS_PER_DAY` | 200 | Later callers hear "lines busy" |
| `MAX_SMS_PER_DAY` | 50 | Later texts are logged as failed (`daily_limit`) |
| `MAX_CALL_DURATION_SECONDS` | 600 | Hard limit per call |
| `CALLER_RATE_LIMIT` / window | 6 per 10 minutes | Per caller number |
| `DATA_RETENTION_DAYS` | 30 | Transcripts and personal details removed after this |

Twilio trial accounts can only call and text verified numbers and play a trial notice; upgrade the account so anyone can call. A browser call (the website's Live demo) works without either.

## 6. Other hosts

- **A VM (any cloud):** install Docker, copy `.env`, run `docker compose up -d --build`, and put Caddy or nginx in front for HTTPS (both proxy WebSockets). Remove the `127.0.0.1` port bindings only if you need remote database access; you normally do not.
- **Fly.io / Railway:** deploy `backend/Dockerfile` and `frontend/Dockerfile` as two apps, attach managed Postgres and Redis, and set the same variables. Both platforms proxy WebSockets.

Avoid serverless platforms that cap request duration (for example function-based hosting): a call's WebSocket stays open for minutes.

## 7. Rolling back

Render keeps previous deploys; **Rollback** in the service's Events tab redeploys one. Database migrations are additive so far; check `backend/migrations/versions/` before rolling back across a migration.
