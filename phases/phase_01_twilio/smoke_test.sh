#!/usr/bin/env bash
# Phase 1 smoke test: signed mock Twilio webhooks, locally and through the tunnel.
# Run from the repository root with the backend and tunnel running.
set -uo pipefail
root=$(pwd)
py=python
for candidate in "$root/backend/.venv/bin/python" "$root/backend/.venv/Scripts/python.exe"; do
  [ -x "$candidate" ] && py="$candidate"
done
failed=0
sid="CA$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')"

expect() {  # expect <name> <expected HTTP code> <args...>
  local name="$1" code="$2"; shift 2
  out=$(cd backend && "$py" -m scripts.twilio_mock_call "$@" 2>&1)
  if echo "$out" | grep -q "^HTTP $code"; then echo "PASS  $name"; else echo "FAIL  $name"; echo "$out" | head -5; failed=$((failed + 1)); fi
}

expect "local: signed incoming call -> 200 TwiML"      200 --call-sid "$sid"
expect "local: forged signature -> 403"                403 --bad-signature
expect "local: status callback completed -> 204"       204 --status completed --call-sid "$sid"
expect "tunnel: signed incoming call -> 200 TwiML"     200 --via-public
expect "tunnel: forged signature -> 403"               403 --via-public --bad-signature

if [ "$failed" -gt 0 ]; then echo "$failed check(s) failed"; exit 1; fi
echo "All Phase 1 mock checks passed. Now place a real call to confirm audio."
