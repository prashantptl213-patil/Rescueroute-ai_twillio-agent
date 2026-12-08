"""Operator authentication for the dashboard and operator API.

Requests carry ``Authorization: Bearer <DASHBOARD_TOKEN>``. The token is
compared in constant time. Without a configured token the operator API is
off (503), never open.

Wrong tokens are counted per client address; past the limit they get 429 with
Retry-After. The right token is always accepted: behind a proxy many clients
share one address (and forwarded addresses can be spoofed), so blocking by
address must never lock the real operator out. Guessing is not a realistic
threat either way: the token has at least 32 characters (setup generates 43
random ones).
"""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from app.config import Settings
from app.dependencies import settings_dependency
from app.memory.rate_limit import RateLimiter
from app.utils.logging import get_logger

log = get_logger("app.api.auth")


def _failure_limiter(request: Request, settings: Settings) -> RateLimiter | None:
    redis = getattr(request.app.state, "redis", None)
    if redis is None:
        return None
    return RateLimiter(
        redis,
        prefix="operator-auth",
        limit=settings.operator_auth_failure_limit,
        window_seconds=settings.operator_auth_failure_window_seconds,
        pepper=settings.identity_pepper,
    )


async def require_operator(request: Request, settings: Annotated[Settings, Depends(settings_dependency)]) -> str:
    """The acting operator's audit name; raises 401/429/503 otherwise."""
    if settings.dashboard_token is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Operator access is not configured")
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    expected = settings.dashboard_token.get_secret_value()
    if scheme.lower() == "bearer" and secrets.compare_digest(token.strip().encode(), expected.encode()):
        return "operator:dashboard"

    # Wrong or missing token. Count it per client address; past the limit answer 429 instead of 401.
    log.warning("auth.operator_rejected", path=request.url.path)
    limiter = _failure_limiter(request, settings)
    if limiter is not None:
        client = request.client.host if request.client else "unknown"
        try:
            over_limit = not await limiter.hit(client)
        except Exception as exc:  # noqa: BLE001 - Redis trouble: still a plain 401
            log.warning("auth.throttle_unavailable", error_type=type(exc).__name__)
            over_limit = False
        if over_limit:
            log.warning("auth.operator_throttled", path=request.url.path)
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "Too many failed attempts; try again later",
                headers={"Retry-After": str(settings.operator_auth_failure_window_seconds)},
            )
    raise HTTPException(
        status.HTTP_401_UNAUTHORIZED, "Invalid or missing operator token", headers={"WWW-Authenticate": "Bearer"}
    )


Operator = Annotated[str, Depends(require_operator)]
