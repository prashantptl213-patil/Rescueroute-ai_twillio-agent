# Database schema

PostgreSQL 17, managed with Alembic (`backend/migrations/`). The backend container runs `alembic upgrade head` at start-up; to run it by hand:

```bash
cd backend
alembic upgrade head          # apply all migrations
alembic current               # show the applied revision
```

Models: `backend/app/database/models.py`. Every table has a UUID primary key and `created_at`; most also have `updated_at`.

```mermaid
erDiagram
    providers ||--o{ provider_services : offers
    providers ||--o{ provider_availability : "opens on"
    calls ||--o{ call_transcripts : has
    calls ||--o{ service_requests : produces
    service_requests ||--o{ service_quotes : "is quoted"
    providers ||--o{ service_quotes : quotes
    service_quotes ||--o| bookings : "becomes"
    calls ||--o{ bookings : books
    providers ||--o{ bookings : serves
    bookings ||--o{ booking_status_history : records
    calls ||--o{ tool_execution_logs : logs
    calls ||--o{ notifications : sends
    bookings ||--o{ notifications : about
    calls ||--o| call_reviews : "is reviewed"
```

## Tables

| Table | Purpose | Key columns |
|---|---|---|
| `providers` | Simulated roadside providers | `code`, `name`, `latitude`, `longitude`, `rating`, `base_price_factor`, `price_per_km`, `service_radius_km`, `max_active_jobs`, `current_active_jobs`, `is_available`, `simulated` |
| `provider_services` | Service categories a provider offers | `provider_id`, `category` |
| `provider_availability` | Opening hours per weekday (local time of the demo region) | `provider_id`, `weekday`, `opens_at`, `closes_at` |
| `calls` | One row per phone call | `call_sid` (unique), `caller_masked` (e.g. `+1******6230`), `caller_key` (keyed hash, for rate limits and returning callers), `status`, `workflow_stage`, `end_reason`, `started_at`, `ended_at`, `metrics` (JSON latency and interruption figures) |
| `call_transcripts` | What the caller and agent said | `call_id`, `seq`, `role` (`caller`/`agent`/`system`), `text`, `spoken_at` |
| `service_requests` | The problem being solved | `category`, `issue_summary`, `safety_status`, `vehicle` (JSON), `location_label`, `latitude`, `longitude`, `location_source`, `location_details` |
| `service_quotes` | Price and ETA offered to the caller | `code`, `provider_id`, `category`, `price`, `currency`, `eta_minutes`, `eta_source` (`osrm` or `estimate`), `expires_at`, `status` (`OPEN`, `ACCEPTED`, `EXPIRED`, `SUPERSEDED`), `simulated` |
| `bookings` | Confirmed jobs | `reference` (e.g. `RR-5J2F6Q`, unique), `quote_id` (unique), `idempotency_key` (unique), `status`, `price`, `eta_minutes`, `confirmation_method`, `confirmation_evidence`, `cancelled_at`, `cancel_reason`, `sms_updates`, `simulated` |
| `booking_status_history` | Every status change | `booking_id`, `from_status`, `to_status`, `changed_by` (`agent`, `system`, `operator:<name>`), `note` |
| `tool_execution_logs` | Every tool call | `call_id`, `tool_name`, `status`, `duration_ms`, `workflow_stage` (arguments are not stored) |
| `notifications` | SMS log | `channel`, `kind`, `to_masked`, `provider_message_sid`, `status`, `error_code`, `idempotency_key` (unique) |
| `call_reviews` | AI review of a finished call (one per call) | `provider`, `model`, `summary`, `outcome`, `sentiment`, `quality_score` (0–100), `details` (JSON: caller need, script checks, issues, follow-up) |
| `audit_logs` | Operator and system actions | `actor`, `action`, `entity_type`, `entity_id`, `details` (JSON) |
| `operators` | Reserved for named operator accounts (the dashboard currently uses one bearer token) | `email`, `display_name`, `role` |

Status values are enforced with `CHECK` constraints. Booking statuses: `REQUESTED`, `QUOTED`, `CONFIRMED`, `ASSIGNED`, `EN_ROUTE`, `ARRIVED`, `IN_PROGRESS`, `COMPLETED`, `CANCELLED`, `FAILED`.

## Privacy and retention

- Full phone numbers are never stored: only the masked form and a keyed hash (`CALLER_KEY_SECRET`).
- After `DATA_RETENTION_DAYS` (default 30), transcripts and AI call reviews are deleted and old breakdown coordinates are coarsened to 2 decimal places (about 1 km). Bookings and audit entries stay, without personal details.

## Redis keys

| Key | Contents | Lifetime |
|---|---|---|
| `rr:call:{CallSid}` | Live call state | `SESSION_TTL_SECONDS` |
| transcript, tool log and workflow state per call | Live call data, archived to PostgreSQL when the call ends | `SESSION_TTL_SECONDS` |
| `rr:events:stream` | Capped stream of dashboard events for SSE catch-up | trimmed by length |
| `rr:budget:{name}:{YYYYMMDD}` | Daily call and SMS counters | 2 days |
| `rr:lock:retention` | One retention run at a time across replicas | 1 hour |
