"""Integration tests run against a migrated test database (created on first use)."""

from __future__ import annotations

import warnings

import pytest

from app.database.connection import Database
from tests.conftest import TEST_DATABASE_URL, make_settings, migrate_test_database


@pytest.fixture(scope="session", autouse=True)
def _migrated_test_database() -> None:
    # If PostgreSQL is down, the tests that need it are skipped by their ``services_up`` marker.
    try:
        migrate_test_database()
    except Exception as exc:  # noqa: BLE001
        warnings.warn(f"test database not migrated: {exc!r}", stacklevel=1)


@pytest.fixture
async def db():
    """The migrated test database, with the demo providers seeded."""
    from app.database.repositories.providers import seed_providers
    from app.services.providers import generate_demo_providers

    database = Database(TEST_DATABASE_URL)
    await seed_providers(database.sessionmaker, generate_demo_providers(make_settings()))
    yield database
    await database.dispose()
