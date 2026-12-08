"""Helpers for keeping personal data out of logs and dashboards."""

from __future__ import annotations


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
