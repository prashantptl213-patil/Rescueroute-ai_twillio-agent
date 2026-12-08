# Phase 0 — Project foundation and environment setup

**Status: complete (verified 2026-12-08).**

## 1. Objective
A running, validated development environment: backend, frontend, PostgreSQL and Redis, with central configuration, structured logging and health checks.

## 2. Why this phase is necessary
Every later phase depends on configuration that fails loudly, logs that can be traced per request and per call, and data services that are reachable. Getting these right before adding real-time audio means that when a call fails later, the cause is in that phase's code, not the environment.

## 3. Architecture
```text
Browser :3000 ──► Next.js (standalone) ──fetch──► FastAPI :8000
                                                    │  RequestContextMiddleware (X-Request-ID)
                                                    │  CORS (FRONTEND_ORIGIN only)
                                                    │  /health        liveness, no dependencies
                                                    │  /health/ready  PostgreSQL + Redis probes, feature report
                                                    ├──► PostgreSQL 17  127.0.0.1:55432 (asyncpg, SQLAlchemy 2.1)
                                                    └──► Redis 7.4      127.0.0.1:56379 (redis.asyncio, AOF)
```

## 4. Dependencies
Pinned in [backend/requirements.txt](../../../backend/requirements.txt) and [frontend/package.json](../../../frontend/package.json). Docker images: `postgres:17-alpine`, `redis:7.4-alpine`, `python:3.12-slim`, `node:22-alpine`.

## 5. Files created
| File | Purpose |
|---|---|
| `backend/app/config.py` | Pydantic Settings: validation, secret wrapping, feature report, production checks |
| `backend/app/utils/logging.py` | structlog setup, JSON outside development, secret redaction |
| `backend/app/middleware/request_context.py` | Request ID binding and request logging (HTTP and WebSocket) |
| `backend/app/exceptions/handlers.py` | Consistent error responses, no internal details leaked |
| `backend/app/database/connection.py` | Async engine, session factory, `ping()` |
| `backend/app/memory/redis_client.py` | Async Redis client, `ping_redis()` |
| `backend/app/api/health.py`, `api/router.py` | Liveness and readiness endpoints |
| `backend/app/main.py` | App factory and lifespan |
| `backend/scripts/check_env.py` | Validates `.env` and prints variable names, never values |
| `backend/tests/**` | Configuration, redaction and health tests |
| `frontend/` | Next.js 16 app with a backend status page |
| `docker-compose.yml`, `*/Dockerfile` | Four services with health checks, volumes, internal network, non-root users |
| `.env.example`, `docs/setup.md` | Every variable, where it comes from, and tunnel setup |

## 6–10. Configure, install, run
See [docs/setup.md](../../setup.md). Short version:
```bash
cp .env.example .env               # fill in
docker compose up -d --build
```

## 11. Testing
```bash
cd backend && .venv/Scripts/python -m pytest -q     # Linux/macOS: .venv/bin/python
bash docs/build-log/phase_00_setup/smoke_test.sh            # or: pwsh docs/build-log/phase_00_setup/smoke_test.ps1
```

## 12. Expected output
```text
23 passed
PASS  backend /health returns ok
PASS  backend /health/ready: postgres and redis up
PASS  environment validates
PASS  frontend responds
PASS  docker services healthy
All Phase 0 checks passed
```
`GET /health/ready` returns `{"status":"ready","checks":{"postgres":{"status":"up",…},"redis":{"status":"up",…}},"features":{…}}`.

## 13. Common errors
| Symptom | Cause and fix |
|---|---|
| `Bind for 0.0.0.0:8000 failed: port is already allocated` | Another stack or a local uvicorn holds the port. `docker ps` to find it. |
| Readiness shows postgres `down` with `InvalidPasswordError` | `pgdata` was created with a different `POSTGRES_PASSWORD`. Use the original password, or `docker compose down -v` (deletes data). |
| `DATABASE_URL` points at port 5432 | That is the default PostgreSQL port and may be another project's database. This stack uses 55432. |
| `DASHBOARD_TOKEN must be at least 32 characters` | Generate one: `python -c "import secrets; print(secrets.token_urlsafe(32))"`. |
| `PUBLIC_BASE_URL must be an origin` | Remove any path such as `/voice/incoming`. |
| Frontend shows "Backend unreachable" | `NEXT_PUBLIC_API_BASE_URL` is inlined at build time. Rebuild the frontend image after changing it, and check `FRONTEND_ORIGIN` for CORS. |

## 14. Debugging
- `docker compose logs -f backend`: every line carries `request_id`, and responses echo it as `X-Request-ID`.
- `LOG_LEVEL=DEBUG` gives more detail. Secrets are redacted in all log output.
- `python -m scripts.check_env` shows which features are missing which variables.

## 15. Acceptance criteria
- [x] FastAPI starts successfully
- [x] PostgreSQL is healthy
- [x] Redis is healthy
- [x] Frontend starts successfully
- [x] Environment variables are validated
- [x] `/health` returns a successful status

## 16. Actual test results (2026-12-08, Windows 11, Docker 29.8)
- `pytest`: **23 passed, 0 failed, 0 skipped**, with PostgreSQL and Redis running. Without them, 22 pass and the real-service readiness test is reported as skipped.
- `ruff check`: no findings. `eslint` and `tsc --noEmit`: no errors.
- `docker compose up -d --build`: all four services `healthy`.
- `smoke_test.sh` and `smoke_test.ps1`: 5 of 5 checks passed.
- Not tested: the public tunnel. ngrok was not running during verification (`ERR_NGROK_3200`). Phase 1 tests it.

## 17. Remaining limitations
- `/health/ready` is unauthenticated and reveals which features are configured (names only, no values). Phase 11 decides whether to restrict it.
- No database schema yet; Alembic migrations arrive in Phase 6.
- shadcn/ui, Recharts and React Leaflet are installed in Phase 10, when the dashboard needs them.

## 18. Next phase
Phase 1, Twilio incoming call. Start ngrok on port 8000, make sure `PUBLIC_BASE_URL` matches the tunnel exactly, then point the Twilio number's voice webhook at `POST {PUBLIC_BASE_URL}/voice/incoming`.
