"""Operator authentication for the dashboard and operator API.

Requests carry ``Authorization: Bearer <DASHBOARD_TOKEN>``. The token is
compared in constant time. Without a configured token the operator API is
off (503), never open.
"""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from app.config import Settings
from app.dependencies import settings_dependency
from app.utils.logging import get_logger

log = get_logger("app.api.auth")


def require_operator(request: Request, settings: Annotated[Settings, Depends(settings_dependency)]) -> str:
    """The acting operator's audit name; raises 401/503 otherwise."""
    if settings.dashboard_token is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Operator access is not configured")
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    expected = settings.dashboard_token.get_secret_value()
    if scheme.lower() != "bearer" or not secrets.compare_digest(token.strip().encode(), expected.encode()):
        log.warning("auth.operator_rejected", path=request.url.path)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Invalid or missing operator token", headers={"WWW-Authenticate": "Bearer"}
        )
    return "operator:dashboard"


Operator = Annotated[str, Depends(require_operator)]
