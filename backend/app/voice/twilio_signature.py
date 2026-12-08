"""Verification that HTTP webhooks really come from Twilio.

Twilio signs each request with HMAC over the exact public URL it called plus
the sorted POST parameters, and sends the result in ``X-Twilio-Signature``.

Behind ngrok or a load balancer the URL the app sees (``http://backend:8000``)
differs from the one Twilio signed (``https://<public host>``). The URL is
therefore rebuilt from ``PUBLIC_BASE_URL`` and the request path and query,
never from ``Host`` or ``X-Forwarded-*`` headers that a caller could forge.

Two signing modes exist:

* Default: HMAC-SHA1 keyed with the account Auth Token.
* Webhook Signature Settings: the request carries
  ``X-Twilio-Webhooks-Signature-Settings: key=...,algorithm=HMAC_SHA256`` and
  is keyed with a shared key, configured here as ``TWILIO_WEBHOOK_SHARED_KEY``.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from starlette.datastructures import FormData
from twilio.request_validator import (
    HMAC_SHA1,
    SIGNATURE_HEADER,
    SIGNATURE_SETTINGS_HEADER,
    RequestValidator,
    get_signature_algorithm,
)

from app.config import Settings
from app.dependencies import settings_dependency
from app.utils.logging import get_logger

log = get_logger("app.voice.signature")

MAX_FORM_BYTES = 64 * 1024  # Twilio voice webhooks are a few kilobytes.


def public_request_url(settings: Settings, request: Request) -> str:
    """The URL Twilio requested, rebuilt from the configured public origin."""
    if settings.public_origin is None:
        raise ValueError("PUBLIC_BASE_URL is not configured")
    url = settings.public_origin + request.url.path
    if request.url.query:
        url += "?" + request.url.query
    return url


def signing_key(settings: Settings, algorithm: str) -> str | None:
    if algorithm.upper() == HMAC_SHA1:
        return settings.twilio_auth_token.get_secret_value() if settings.twilio_auth_token else None
    return settings.twilio_webhook_shared_key.get_secret_value() if settings.twilio_webhook_shared_key else None


def is_valid_signature(
    settings: Settings, url: str, params: FormData | dict[str, str], signature: str | None, settings_header: str | None
) -> bool:
    if not signature:
        return False
    algorithm = get_signature_algorithm(settings_header)
    key = signing_key(settings, algorithm)
    if key is None:
        log.error("twilio.signature.no_key", algorithm=algorithm)
        return False
    return RequestValidator(key).validate(url, params, signature, algorithm=algorithm)


async def verified_twilio_form(
    request: Request, settings: Annotated[Settings, Depends(settings_dependency)]
) -> FormData:
    """FastAPI dependency: the request's form fields, only if Twilio signed them.

    Raises 503 when the server cannot validate (missing configuration) and
    403 when the signature or account is wrong. Twilio does not retry 403s,
    so a misconfiguration shows up immediately in the Twilio debugger.
    """
    if settings.twilio_auth_token is None or settings.public_origin is None:
        log.error("twilio.webhook.not_configured", missing=settings.missing_for("voice"))
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Voice webhooks are not configured")

    length = request.headers.get("content-length")
    if length is not None and (not length.isdigit() or int(length) > MAX_FORM_BYTES):
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Request body too large")

    form = await request.form()
    url = public_request_url(settings, request)
    if not is_valid_signature(
        settings, url, form, request.headers.get(SIGNATURE_HEADER), request.headers.get(SIGNATURE_SETTINGS_HEADER)
    ):
        log.warning(
            "twilio.signature.invalid",
            path=request.url.path,
            has_signature=SIGNATURE_HEADER in request.headers,
            signed_url=url,
        )
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Invalid Twilio signature")

    account_sid = form.get("AccountSid")
    if settings.twilio_account_sid and account_sid != settings.twilio_account_sid:
        log.warning("twilio.webhook.wrong_account", path=request.url.path)
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Unexpected Twilio account")

    return form


TwilioForm = Annotated[FormData, Depends(verified_twilio_form)]
