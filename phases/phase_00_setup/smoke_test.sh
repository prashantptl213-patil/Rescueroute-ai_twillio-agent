#!/usr/bin/env bash
# Phase 0 smoke test (Linux/macOS/Git Bash). Run from the repository root after:
#   docker compose up -d --build
set -uo pipefail
BACKEND="${BACKEND:-http://localhost:8000}"
FRONTEND="${FRONTEND:-http://localhost:3000}"
failed=0

step() {
  local name="$1"; shift
  if output=$("$@" 2>&1); then echo "PASS  $name"; else echo "FAIL  $name - $output"; failed=$((failed + 1)); fi
}

check_health() { curl -fsS -m 5 "$BACKEND/health" | grep -q '"status":"ok"'; }
check_ready() {
  body=$(curl -sS -m 10 "$BACKEND/health/ready")
  echo "$body" | grep -q '"postgres":{"status":"up"' && echo "$body" | grep -q '"redis":{"status":"up"' || { echo "$body"; return 1; }
}
check_env() {
  local root py=python
  root=$(pwd)
  for candidate in "$root/backend/.venv/bin/python" "$root/backend/.venv/Scripts/python.exe"; do
    [ -x "$candidate" ] && py="$candidate"
  done
  (cd backend && "$py" -m scripts.check_env)
}
check_frontend() { curl -fsS -m 10 -o /dev/null "$FRONTEND/"; }
check_docker() {
  unhealthy=$(docker compose ps --format '{{.Service}} {{.Status}}' | grep -v '(healthy)')
  [ -z "$unhealthy" ] || { echo "not healthy: $unhealthy"; return 1; }
}

step "backend /health returns ok" check_health
step "backend /health/ready: postgres and redis up" check_ready
step "environment validates" check_env
step "frontend responds" check_frontend
step "docker services healthy" check_docker

if [ "$failed" -gt 0 ]; then echo "$failed check(s) failed"; exit 1; fi
echo "All Phase 0 checks passed"
