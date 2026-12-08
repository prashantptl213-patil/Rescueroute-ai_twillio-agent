"""Phase 0: health endpoints against real PostgreSQL and Redis.

Requires ``docker compose up -d postgres redis``. Tests that need the services
are skipped (not passed) when they are unreachable.
"""

from __future__ import annotations

import socket
from urllib.parse import urlparse

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import TEST_DATABASE_URL, TEST_REDIS_URL, make_settings


def _reachable(url: str) -> bool:
    parsed = urlparse(url.replace("+asyncpg", ""))
    try:
        with socket.create_connection((parsed.hostname, parsed.port), timeout=1):
            return True
    except OSError:
        return False


services_up = pytest.mark.skipif(
    not (_reachable(TEST_DATABASE_URL) and _reachable(TEST_REDIS_URL)),
    reason="PostgreSQL/Redis not reachable; run: docker compose up -d postgres redis",
)


def test_liveness_needs_no_dependencies() -> None:
    # Point at ports where nothing listens: /health must still succeed.
    app = create_app(make_settings(database_url="postgresql://x:y@127.0.0.1:1/x", redis_url="redis://127.0.0.1:1/0"))
    with TestClient(app) as client:
        r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.headers["x-request-id"]


def test_readiness_reports_down_dependencies_with_503() -> None:
    app = create_app(make_settings(database_url="postgresql://x:y@127.0.0.1:1/x", redis_url="redis://127.0.0.1:1/0"))
    with TestClient(app) as client:
        r = client.get("/health/ready")
    assert r.status_code == 503
    body = r.json()
    assert body["checks"]["postgres"]["status"] == "down"
    assert body["checks"]["redis"]["status"] == "down"
    assert "x:y" not in r.text


def test_valid_request_id_is_echoed_and_invalid_replaced() -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        good = client.get("/health", headers={"X-Request-ID": "abcdef123456"})
        bad = client.get("/health", headers={"X-Request-ID": "bad id\nInjected: yes"})
    assert good.headers["x-request-id"] == "abcdef123456"
    assert bad.headers["x-request-id"] != "bad id\nInjected: yes"


def test_unknown_route_uses_error_shape() -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        r = client.get("/does-not-exist")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "http_404"
    assert r.json()["error"]["request_id"] == r.headers["x-request-id"]


@pytest.mark.integration
@services_up
def test_readiness_with_real_services() -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        r = client.get("/health/ready")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready"
    assert body["checks"]["postgres"]["status"] == "up"
    assert body["checks"]["redis"]["status"] == "up"
