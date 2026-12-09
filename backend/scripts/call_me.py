"""Ask the running backend to ring a phone and connect it to the agent.

    cd backend
    python -m scripts.call_me +919812345678
    python -m scripts.call_me +919812345678 --backend https://<your-public-backend>

The number must be on OUTBOUND_CALL_ALLOWLIST and ENABLE_OUTBOUND_CALLS=true.
Reads DASHBOARD_TOKEN from .env; never prints it.
"""

from __future__ import annotations

import argparse
import sys

import httpx

from app.config import Settings
from app.utils.privacy import mask_phone


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("number", help="E.164 number to ring, for example +919812345678")
    parser.add_argument("--backend", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    settings = Settings()
    if settings.dashboard_token is None:
        print("DASHBOARD_TOKEN is not set in .env")
        return 2
    try:
        response = httpx.post(
            f"{args.backend.rstrip('/')}/api/calls/outbound",
            json={"to": args.number},
            headers={"Authorization": f"Bearer {settings.dashboard_token.get_secret_value()}"},
            timeout=30,
        )
    except httpx.HTTPError as exc:
        print(f"Could not reach the backend at {args.backend}: {type(exc).__name__}")
        return 1
    if response.status_code == 202:
        body = response.json()
        print(f"Ringing {body['to']} (call {body['call_sid']}). Answer the phone and talk to the agent.")
        return 0
    is_json = response.headers.get("content-type", "").startswith("application/json")
    detail = response.json().get("detail") if is_json else ""
    print(f"Not placed for {mask_phone(args.number)}: HTTP {response.status_code} {detail}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
