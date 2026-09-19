from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.integration
def test_migration_upgrade_downgrade_upgrade() -> None:
    if not os.environ.get("GRIDCREW_DATABASE_URL"):
        pytest.skip("GRIDCREW_DATABASE_URL is required for migration integration")
    config = Config(ROOT / "migrations/alembic.ini")

    command.upgrade(config, "head")
    command.downgrade(config, "base")
    command.upgrade(config, "head")
