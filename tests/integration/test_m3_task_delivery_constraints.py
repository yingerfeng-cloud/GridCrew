"""Prepared real PostgreSQL counterexamples; not run while database verification is paused."""

import asyncio
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from gridcrew_contracts.task_delivery import TASK_DELIVERY_KIND, TASK_DELIVERY_SOURCE
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m2_task_delivery import _seed_task_source
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url

pytestmark = pytest.mark.integration


async def test_delivery_additive_indexes_and_deferred_guards_exist_on_real_postgres() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            indexes = set(
                await connection.scalars(
                    text(
                        "SELECT indexname FROM pg_indexes WHERE indexname IN "
                        "('uq_agent_delivery_task','uq_task_agent_delivery')"
                    )
                )
            )
            assert indexes == {"uq_agent_delivery_task", "uq_task_agent_delivery"}
            rows = (
                await connection.execute(
                    text(
                        "SELECT tgname,tgdeferrable,tginitdeferred FROM pg_trigger "
                        "WHERE tgname IN ('trg_task_agent_delivery_graph',"
                        "'trg_task_agent_delivery_member','trg_task_agent_delivery_operation')"
                    )
                )
            ).all()
            assert len(rows) == 3 and all(r.tgdeferrable and r.tginitdeferred for r in rows)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("convert", [False, True])
async def test_unrelated_or_ordinary_evidence_cannot_become_task_delivery(convert: bool) -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    ids, _ = await _seed_task_source(engine)
    identity = uuid4()
    now = datetime.now(UTC)
    try:
        async with engine.begin() as connection:
            with pytest.raises(
                DBAPIError,
                match=("immutable" if convert else "must commit as their exact original graph"),
            ):
                async with connection.begin_nested():
                    await connection.execute(
                        text(
                            "INSERT INTO evidence "
                            "(id,tenant_id,organization_id,workspace_id,source_kind,source,"
                            "data_time,checksum,verification_status,verification_details,schema_version,"
                            "actor_id,correlation_id,trace_id) VALUES "
                            "(:id,:tenant,:organization,:workspace,:kind,:source,:now,:sha,'verified',"
                            "CAST(:body AS jsonb),1,:owner,"
                            "'native-delivery-fixture','native-fixture')"
                        ),
                        {
                            **ids,
                            "id": identity,
                            "kind": "ordinary-fixture" if convert else TASK_DELIVERY_KIND,
                            "source": TASK_DELIVERY_SOURCE,
                            "now": now,
                            "sha": "a" * 64,
                            "body": json.dumps(
                                {"task_id": str(uuid4()), "operation_id": str(uuid4())}
                            ),
                        },
                    )
                    if convert:
                        await connection.execute(
                            text(
                                "UPDATE evidence SET source_kind=:kind "
                                "WHERE tenant_id=:tenant AND id=:id"
                            ),
                            {"kind": TASK_DELIVERY_KIND, "tenant": ids["tenant"], "id": identity},
                        )
                    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM evidence WHERE tenant_id=:tenant AND id=:id"),
                    {"tenant": ids["tenant"], "id": identity},
                )
                == 0
            )
    finally:
        await engine.dispose()
