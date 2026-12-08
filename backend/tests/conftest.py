"""Shared test fixtures.

Tests never read the developer's ``.env``: settings are built explicitly with
``_env_file=None`` so results do not depend on local secrets.
"""

from __future__ import annotations

import os

import pytest

from app.config import Settings, get_settings

# Integration tests reach the Docker Compose services on their host ports.
TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL", "postgresql+asyncpg://rescue:rescue_dev_password@127.0.0.1:55432/rescue"
)
TEST_REDIS_URL = os.getenv("TEST_REDIS_URL", "redis://127.0.0.1:56379/15")


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "app_env": "test",
        "database_url": TEST_DATABASE_URL,
        "redis_url": TEST_REDIS_URL,
        "log_level": "WARNING",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> None:
    get_settings.cache_clear()
