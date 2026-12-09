"""Shared test fixtures.

Tests never read the developer's ``.env``: settings are built explicitly with
``_env_file=None`` so results do not depend on local secrets.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.config import Settings, get_settings

# Integration tests reach the Docker Compose services on their host ports.
# A separate database so tests never touch development data; created and migrated on demand.
TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL", "postgresql+asyncpg://rescue:rescue_dev_password@127.0.0.1:55432/rescue_test"
)
TEST_REDIS_URL = os.getenv("TEST_REDIS_URL", "redis://127.0.0.1:56379/15")


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "app_env": "test",
        "database_url": TEST_DATABASE_URL,
        "redis_url": TEST_REDIS_URL,
        "log_level": "WARNING",
        # Every test calls from the same test number; rate limiting has its own test.
        "caller_rate_limit": 1000,
        # The simulator would move other tests' bookings along; dispatch tests drive it directly.
        "dispatch_simulation": False,
        # Daily budgets would accumulate across test runs in the test Redis; budget tests set their own.
        "max_calls_per_day": 0,
        "max_sms_per_day": 0,
        # Several suites send wrong operator tokens on purpose; the throttle test sets its own limit.
        "operator_auth_failure_limit": 10_000,
        # The retention task would run in every test app; retention tests call the service directly.
        "data_retention_days": 0,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> None:
    get_settings.cache_clear()


_migrated = False


def migrate_test_database() -> None:
    """Create the test database if needed and upgrade it to the latest migration (once per session)."""
    global _migrated
    if _migrated:
        return
    import asyncio

    import asyncpg
    from alembic import command
    from alembic.config import Config
    from sqlalchemy.engine import make_url

    url = make_url(TEST_DATABASE_URL)

    async def ensure_database() -> None:
        admin = await asyncpg.connect(
            host=url.host, port=url.port, user=url.username, password=url.password, database="postgres"
        )
        try:
            if not await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", url.database):
                await admin.execute(f'CREATE DATABASE "{url.database}"')
        finally:
            await admin.close()

    asyncio.run(ensure_database())
    config = Config(str(Path(__file__).resolve().parent.parent / "alembic.ini"))
    config.attributes["database_url"] = TEST_DATABASE_URL
    config.attributes["skip_logging_config"] = True
    command.upgrade(config, "head")
    _migrated = True


@pytest.fixture
def migrated_db() -> str:
    migrate_test_database()
    return TEST_DATABASE_URL
