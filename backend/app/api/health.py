"""Liveness and readiness endpoints.

* ``GET /health`` - the process is up. Never touches dependencies, so load
  balancers do not restart a healthy process because PostgreSQL blinked.
* ``GET /health/ready`` - PostgreSQL and Redis answer within a timeout and
  configuration is present. Returns 503 when not ready. Reports only whether
  features are configured and the *names* of missing variables, never values.
"""

from __future__ import annotations

import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from redis.asyncio import Redis

from app.config import Settings
from app.database.connection import Database
from app.dependencies import get_database, get_redis, settings_dependency
from app.memory.redis_client import ping_redis
from app.utils.logging import get_logger

router = APIRouter(tags=["health"])
log = get_logger("app.health")


@router.get("/health")
async def health(settings: Annotated[Settings, Depends(settings_dependency)]) -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "rescueroute-backend",
        "version": settings.app_version,
        "environment": settings.app_env,
        "demo_mode": settings.demo_mode,
    }


async def _check(name: str, probe: Any) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        await probe
    except Exception as exc:  # noqa: BLE001 - report every failure as "down"
        log.warning("health.dependency_down", dependency=name, error_type=type(exc).__name__)
        return {"status": "down", "error": type(exc).__name__}
    return {"status": "up", "latency_ms": round((time.perf_counter() - started) * 1000, 1)}


@router.get("/health/ready")
async def ready(
    response: Response,
    settings: Annotated[Settings, Depends(settings_dependency)],
    database: Annotated[Database, Depends(get_database)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> dict[str, Any]:
    checks = {
        "postgres": await _check("postgres", database.ping()),
        "redis": await _check("redis", ping_redis(redis)),
    }
    is_ready = all(c["status"] == "up" for c in checks.values())
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "status": "ready" if is_ready else "not_ready",
        "checks": checks,
        "features": settings.feature_report(),
    }
