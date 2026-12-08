"""Send a correctly signed mock Twilio webhook to a running backend.

Use it to test the webhook path (locally or through the tunnel) without
placing a phone call. The request is signed with your TWILIO_AUTH_TOKEN
over PUBLIC_BASE_URL, exactly as Twilio would sign it.

    python -m scripts.twilio_mock_call                       # POST /voice/incoming to localhost:8000
    python -m scripts.twilio_mock_call --via-public          # same, through PUBLIC_BASE_URL (tunnel)
    python -m scripts.twilio_mock_call --status completed --call-sid CA...   # status callback
    python -m scripts.twilio_mock_call --bad-signature       # expect 403
"""

from __future__ import annotations

import argparse
import secrets
import sys

import httpx
from twilio.request_validator import RequestValidator

from app.config import Settings

FAKE_CALLER = "+15550000000"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--local-url", default="http://localhost:8000")
    parser.add_argument("--via-public", action="store_true", help="send through PUBLIC_BASE_URL instead of local")
    parser.add_argument("--status", help="send a status callback with this CallStatus instead of an incoming call")
    parser.add_argument("--call-sid", default="CA" + secrets.token_hex(16))
    parser.add_argument("--bad-signature", action="store_true")
    args = parser.parse_args()

    settings = Settings()
    if not (settings.twilio_auth_token and settings.public_origin and settings.twilio_account_sid):
        print("Needs TWILIO_AUTH_TOKEN, TWILIO_ACCOUNT_SID and PUBLIC_BASE_URL in .env")
        return 2

    path = "/voice/status" if args.status else "/voice/incoming"
    params = {"CallSid": args.call_sid, "AccountSid": settings.twilio_account_sid}
    if args.status:
        params["CallStatus"] = args.status
    else:
        params |= {
            "From": FAKE_CALLER,
            "To": settings.twilio_phone_number or "",
            "CallStatus": "ringing",
            "Direction": "inbound",
        }

    signature = RequestValidator(settings.twilio_auth_token.get_secret_value()).compute_signature(
        settings.public_origin + path, params
    )
    if args.bad_signature:
        signature = "invalid" + signature[7:]

    base = settings.public_origin if args.via_public else args.local_url.rstrip("/")
    print(f"POST {base}{path}  CallSid={args.call_sid}")
    response = httpx.post(
        base + path,
        data=params,
        headers={"X-Twilio-Signature": signature, "ngrok-skip-browser-warning": "1"},
        timeout=15,
    )
    print(f"HTTP {response.status_code}")
    print(response.text[:2000])
    return 0 if response.is_success else 1


if __name__ == "__main__":
    sys.exit(main())
