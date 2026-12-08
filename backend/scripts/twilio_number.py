"""Show, or set, the Twilio phone number's voice webhook configuration.

    python -m scripts.twilio_number            # read-only: show current settings and account type
    python -m scripts.twilio_number --apply    # point the number at PUBLIC_BASE_URL

--apply sets "A call comes in" to POST {PUBLIC_BASE_URL}/voice/incoming and
"Call status changes" to POST {PUBLIC_BASE_URL}/voice/status. The previous
values are printed first so they can be restored by hand in the Console.
"""

from __future__ import annotations

import argparse
import sys

from twilio.rest import Client

from app.config import Settings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="update the number's webhooks")
    args = parser.parse_args()

    settings = Settings()
    missing = settings.missing_for("sms")  # SID, auth token, phone number
    if missing:
        print("Missing: " + ", ".join(missing))
        return 2

    client = Client(settings.twilio_account_sid, settings.twilio_auth_token.get_secret_value())  # type: ignore[union-attr]
    account = client.api.v2010.accounts(settings.twilio_account_sid).fetch()
    print(f"Account type: {account.type}  status: {account.status}")
    if account.type == "Trial":
        print("  Trial: only verified caller IDs can call this number, and calls start with a trial notice.")

    numbers = client.incoming_phone_numbers.list(phone_number=settings.twilio_phone_number, limit=2)
    if not numbers:
        print(f"{settings.twilio_phone_number} is not an incoming number on this account.")
        return 1
    number = numbers[0]

    print(f"Number: {number.phone_number}  ({number.friendly_name})")
    print(f"  Voice capable: {number.capabilities.get('voice')}  SMS capable: {number.capabilities.get('sms')}")
    print(f"  A call comes in:     {number.voice_method} {number.voice_url or '(none)'}")
    print(f"  Call status changes: {number.status_callback_method} {number.status_callback or '(none)'}")
    if number.voice_application_sid:
        print(f"  NOTE: a TwiML App ({number.voice_application_sid}) overrides the voice URL.")
    if number.trunk_sid:
        print(f"  NOTE: a SIP trunk ({number.trunk_sid}) handles this number.")

    if not args.apply:
        return 0
    if not settings.public_origin:
        print("PUBLIC_BASE_URL is not set")
        return 2

    voice_url = settings.public_origin + "/voice/incoming"
    status_url = settings.public_origin + "/voice/status"
    updated = number.update(
        voice_url=voice_url, voice_method="POST", status_callback=status_url, status_callback_method="POST"
    )
    print("Updated:")
    print(f"  A call comes in:     {updated.voice_method} {updated.voice_url}")
    print(f"  Call status changes: {updated.status_callback_method} {updated.status_callback}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
