"""Helpers for keeping personal data out of logs and dashboards."""

from __future__ import annotations

import hashlib
import hmac


def mask_phone(number: str | None) -> str | None:
    """Keep the country/leading digit and last four digits: ``+15551234567`` -> ``+1******4567``.

    Non-numeric caller IDs that Twilio sends (``anonymous``, ``restricted``)
    are returned unchanged because they identify no one.
    """
    if not number:
        return number
    digits = number.lstrip("+")
    if not digits.isdigit():
        return number
    if len(digits) <= 4:
        return "*" * len(number)
    prefix = "+" if number.startswith("+") else ""
    return f"{prefix}{digits[0]}{'*' * (len(digits) - 5)}{digits[-4:]}"


def caller_key(number: str | None, secret: bytes) -> str | None:
    """A keyed hash identifying a phone number (E.164) without storing it; None for withheld numbers.

    Phone numbers are a small space: a plain hash could be reversed by trying every number, a keyed hash
    cannot without the server secret.
    """
    if not number or not number.startswith("+") or not number[1:].isdigit():
        return None
    return hmac.new(secret, number.encode(), hashlib.sha256).hexdigest()[:32]
