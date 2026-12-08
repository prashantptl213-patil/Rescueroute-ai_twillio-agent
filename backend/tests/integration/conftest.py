"""Integration tests run against a migrated test database (created on first use)."""

from __future__ import annotations

import warnings

import pytest

from tests.conftest import migrate_test_database


@pytest.fixture(scope="session", autouse=True)
def _migrated_test_database() -> None:
    # If PostgreSQL is down, the tests that need it are skipped by their ``services_up`` marker.
    try:
        migrate_test_database()
    except Exception as exc:  # noqa: BLE001
        warnings.warn(f"test database not migrated: {exc!r}", stacklevel=1)
