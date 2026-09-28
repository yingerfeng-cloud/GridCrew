"""Reconcile only an explicitly isolated M2 test database against real Temporal."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import cast

from alembic import command
from alembic.config import Config
from gridcrew_application import AuthorizationService, TemporalDispatchService
from gridcrew_dispatcher.main import TemporalTaskClient
from gridcrew_persistence import SqlTemporalDispatchStore
from gridcrew_temporal_workflows import DATA_CONVERTER
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts.verification_support import load_env_file  # noqa: E402


async def _run(application_url: str, temporal_address: str) -> None:
    engine = create_async_engine(application_url)
    try:
        async with engine.connect() as connection:
            original = set(
                (
                    await connection.execute(
                        text(
                            "SELECT run_id FROM workflow_execution_runs WHERE close_status IS NULL"
                        )
                    )
                ).scalars()
            )
        assert len(original) >= 50, "this diagnostic requires a real isolated backlog"
        client = await Client.connect(temporal_address, data_converter=DATA_CONVERTER)
        service = TemporalDispatchService(
            cast(AuthorizationService, object()),
            SqlTemporalDispatchStore.from_engine(engine),
            TemporalTaskClient(client),
            environment="test",
        )
        closed = 0
        rounds = (len(original) + 49) // 50 + 1
        for _ in range(rounds):
            closed += await service.reconcile_closed(limit=50)
        async with engine.connect() as connection:
            attempted = set(
                (
                    await connection.execute(
                        text(
                            "SELECT run_id FROM workflow_execution_runs "
                            "WHERE last_reconcile_attempt_at IS NOT NULL"
                        )
                    )
                ).scalars()
            )
            unknown = await connection.scalar(
                text("SELECT count(*) FROM execution_projections WHERE sync_status = 'unknown'")
            )
        assert original <= attempted, "old unknown runs still starve reconciliation"
        print(
            json.dumps(
                {
                    "original_open_runs": len(original),
                    "rounds": rounds,
                    "attempted_original_runs": len(original & attempted),
                    "verified_closes": closed,
                    "unknown_projections": unknown,
                },
                sort_keys=True,
            )
        )
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--postgres-port", type=int, required=True)
    parser.add_argument("--database-name", required=True)
    parser.add_argument("--temporal-address", required=True)
    args = parser.parse_args()
    if not args.env_file.is_file() or not re.fullmatch(
        r"gridcrew_test(?:_[a-z0-9_]+)?", args.database_name
    ):
        parser.error("an existing isolated gridcrew_test database is required")
    values = load_env_file(args.env_file)
    migration_url = (
        "postgresql+asyncpg://gridcrew_migrator:"
        f"{values['GRIDCREW_MIGRATION_POSTGRES_PASSWORD']}"
        f"@127.0.0.1:{args.postgres_port}/{args.database_name}"
    )
    application_url = (
        "postgresql+asyncpg://gridcrew:"
        f"{values['GRIDCREW_POSTGRES_PASSWORD']}"
        f"@127.0.0.1:{args.postgres_port}/{args.database_name}"
    )
    from os import environ

    environ["GRIDCREW_DATABASE_URL"] = migration_url
    command.upgrade(Config(ROOT / "migrations/alembic.ini"), "head")
    asyncio.run(_run(application_url, args.temporal_address))


if __name__ == "__main__":
    main()
