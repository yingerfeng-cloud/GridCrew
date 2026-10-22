"""Prepared owned PostgreSQL catalog/negative checks; no model or runtime acceptance."""

import asyncio

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.fixtures.m3_calibration import plan
from tests.integration.test_m2_task_delivery import _seed_task_source
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url

pytestmark = pytest.mark.integration


async def test_calibration_sources_are_scoped_append_only_and_deferred() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            for name in ("runs", "tasks", "sends", "receipts", "stops"):
                table = "model_calibration_" + name
                keys = await connection.run_sync(lambda c, t: inspect(c).get_foreign_keys(t), table)
                assert keys and all(k["constrained_columns"][0] == "tenant_id" for k in keys)
                assert await connection.scalar(
                    text(
                        "SELECT tgdeferrable AND tginitdeferred FROM pg_trigger WHERE tgname=:name"
                    ),
                    {"name": table + "_graph"},
                )
                assert await connection.scalar(
                    text("SELECT count(*)=1 FROM pg_trigger WHERE tgname=:name"),
                    {"name": table + "_immutable"},
                )
            graph = await connection.scalar(
                text("SELECT pg_get_functiondef('gridcrew_calibration_graph()'::regprocedure)")
            )
            for fragment in (
                "unverified",
                "public_reference_only",
                "m3-acceptance-v1",
                "r.amount<>1",
                "a.limit_amount>2",
                "calibration request limit",
            ):
                assert fragment in graph
    finally:
        await engine.dispose()


async def test_plan_without_original_task_and_funding_graph_is_rejected_at_commit() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        ids, _ = await _seed_task_source(engine)
        p = plan().model_copy(update={"tenant_id": ids["tenant"]})
        with pytest.raises(DBAPIError, match="Task graph differs"):
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "INSERT INTO model_calibration_runs(tenant_id,run_id,checksum,document) "
                        "VALUES (:tenant,:identity,:checksum,CAST(:document AS jsonb))"
                    ),
                    {
                        "tenant": p.tenant_id,
                        "identity": p.run_id,
                        "checksum": p.checksum,
                        "document": p.model_dump_json(),
                    },
                )
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text(
                        "SELECT count(*) FROM model_calibration_runs "
                        "WHERE tenant_id=:tenant AND run_id=:identity"
                    ),
                    {"tenant": p.tenant_id, "identity": p.run_id},
                )
                == 0
            )
    finally:
        await engine.dispose()
