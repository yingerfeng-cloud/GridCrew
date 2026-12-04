from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.integration
def test_migration_upgrade_downgrade_upgrade(monkeypatch: pytest.MonkeyPatch) -> None:
    test_database_url = os.environ.get("GRIDCREW_TEST_DATABASE_URL")
    if not test_database_url:
        pytest.skip("GRIDCREW_TEST_DATABASE_URL is required for migration integration")
    if not test_database_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("migration integration tests require a gridcrew_test* database")
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", test_database_url)
    config = Config(ROOT / "migrations/alembic.ini")

    command.upgrade(config, "head")
    command.downgrade(config, "base")
    command.upgrade(config, "head")
