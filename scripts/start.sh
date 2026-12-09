#!/usr/bin/env bash
# Starts RescueRoute AI locally with Docker: PostgreSQL, Redis, the FastAPI backend and the Next.js frontend.
#
#   ./scripts/start.sh          start (or rebuild after a change)
#   ./scripts/start.sh stop     stop everything (data is kept)
#   ./scripts/start.sh logs     follow backend logs
#
# Creates .env from .env.example if missing, and fills a blank DASHBOARD_TOKEN and CALLER_KEY_SECRET
# with random values (written to .env only, never printed).
set -euo pipefail
cd "$(dirname "$0")/.."

step() { printf '\033[36m==> %s\033[0m\n' "$1"; }

command -v docker >/dev/null || { echo "Docker is not installed: https://docs.docker.com/get-docker/" >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker is not running. Start it and try again." >&2; exit 1; }

case "${1:-start}" in
  stop) exec docker compose down ;;
  logs) exec docker compose logs -f backend ;;
  start) ;;
  *) echo "usage: $0 [start|stop|logs]" >&2; exit 2 ;;
esac

if [ ! -f .env ]; then cp .env.example .env; step "Created .env from .env.example"; fi

secret() { python3 -c "import secrets; print(secrets.token_urlsafe(32))" 2>/dev/null || openssl rand -base64 32 | tr '+/' '-_' | tr -d '='; }
for key in DASHBOARD_TOKEN CALLER_KEY_SECRET; do
  if grep -Eq "^${key}=[[:space:]]*$" .env; then
    value="$(secret)"
    tmp="$(mktemp)"
    awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k && $2 ~ /^[[:space:]]*$/ {print k "=" v; next} {print}' .env > "$tmp" && mv "$tmp" .env
    step "Generated $key (stored in .env)"
  fi
done

if ! grep -Eq '^GOOGLE_API_KEY=[^[:space:]]+' .env; then
  printf '\033[33mWARNING: GOOGLE_API_KEY is empty in .env. The app starts, but the agent cannot talk until you add a key\n         from https://aistudio.google.com/apikey and run this script again.\033[0m\n'
fi

step "Building and starting containers (the first build takes a few minutes)"
docker compose up -d --build

step "Waiting for services to become healthy"
deadline=$(( $(date +%s) + 300 ))
while docker compose ps --format '{{.Service}}={{.Health}}' | grep -vq '=healthy$'; do
  if [ "$(date +%s)" -gt "$deadline" ]; then docker compose ps; echo "Not healthy after 5 minutes. Check: docker compose logs backend" >&2; exit 1; fi
  sleep 3
done

printf '\n\033[32mRescueRoute AI is running.\033[0m\n'
echo "  Website + browser call : http://localhost:3000"
echo "  Operations dashboard   : http://localhost:3000/dashboard  (sign in with DASHBOARD_TOKEN from .env)"
echo "  API reference          : http://localhost:8000/docs"
echo "  Stop                   : ./scripts/start.sh stop"
