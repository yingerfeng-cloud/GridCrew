"""Actual PostgreSQL metadata SELECTs over temporary typed row ports.

The temporary rows intentionally isolate query rejection cases that the separate
producer/deferred-graph tests prohibit from committing to public tables. No guards
are disabled or changed. This is query/JSON/compensation proof, not model, IAM,
Temporal, Artifact bytes or complete business-graph acceptance.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_persistence.models import (
    ActivityOperation,
    ArtifactEvidenceLink,
    ArtifactVersion,
    CompensationReceipt,
    Evidence,
    ExecutionProjection,
    Task,
    TaskDeliverable,
    TaskInputArtifact,
    TemporalDispatchRecord,
)
from gridcrew_persistence.tasks import _task_record
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, create_async_engine

from tests.fixtures.m3_task_deliverable_reads import TaskDeliverableRows
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url

pytestmark = pytest.mark.integration
MODELS = (
    Task,
    TaskDeliverable,
    ArtifactVersion,
    ArtifactEvidenceLink,
    Evidence,
    ActivityOperation,
    CompensationReceipt,
    TaskInputArtifact,
    TemporalDispatchRecord,
    ExecutionProjection,
)


@pytest.fixture
async def native_rows() -> AsyncIterator[tuple[AsyncConnection, TaskDeliverableRows]]:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            transaction = await c.begin()
            for model in MODELS:
                # Fixed ORM table names only; typed PG columns, no fake SQL dialect.
                name = model.__tablename__
                await c.exec_driver_sql(
                    f'CREATE TEMP TABLE "{name}" ON COMMIT DROP AS '  # noqa: S608 -- fixed ORM names
                    f'SELECT * FROM public."{name}" WITH NO DATA'
                )
            yield c, TaskDeliverableRows()
            await transaction.rollback()
    finally:
        await engine.dispose()


async def read_rows(
    c: AsyncConnection,
    f: TaskDeliverableRows,
    *,
    compensation: str | None = None,
    extra_support: bool = False,
) -> Any:
    t = f.task
    now = datetime.now(UTC)
    task = Task(
        id=t.id,
        tenant_id=t.tenant_id,
        organization_id=t.organization_id,
        workspace_id=t.workspace_id,
        requester_principal_id=uuid4(),
        owner_principal_id=uuid4(),
        employee_release_id=uuid4(),
        business_key="query-native-" + t.id.hex,
        goal="Unexecuted metadata query fixture",
        risk_level="low",
        input_manifest={},
        input_digest="b" * 64,
        version=1,
        created_at=now,
    )
    await c.execute(
        insert(Task),
        dict(
            id=task.id,
            tenant_id=task.tenant_id,
            organization_id=task.organization_id,
            workspace_id=task.workspace_id,
            requester_principal_id=task.requester_principal_id,
            owner_principal_id=task.owner_principal_id,
            employee_release_id=task.employee_release_id,
            business_key=task.business_key,
            goal=task.goal,
            risk_level=task.risk_level,
            input_manifest={},
            input_digest=task.input_digest,
            version=1,
            created_at=now,
        ),
    )
    await c.execute(
        insert(TemporalDispatchRecord),
        dict(
            id=uuid4(), tenant_id=t.tenant_id, kind="start", target_id=t.id, status="acknowledged"
        ),
    )
    for model, row in (
        (TaskDeliverable, f.delivery),
        (ArtifactVersion, f.version),
        (ArtifactEvidenceLink, f.link),
        (Evidence, f.evidence),
        (ActivityOperation, f.operation),
    ):
        await c.execute(insert(model), row)
    if extra_support:
        proof_id = uuid4()
        await c.execute(
            insert(ArtifactEvidenceLink), dict(f.link, id=uuid4(), evidence_id=proof_id)
        )
        proof = dict(
            f.evidence,
            id=proof_id,
            verification_details={**f.evidence["verification_details"], "task_id": str(uuid4())},
        )
        await c.execute(insert(Evidence), proof)
    if compensation is not None:
        await c.execute(
            insert(CompensationReceipt),
            dict(
                id=uuid4(),
                tenant_id=t.tenant_id,
                task_id=t.id,
                original_operation_id=f.op_id,
                compensation_operation_id=uuid4(),
                action=compensation,
                result="completed",
            ),
        )
    async with AsyncSession(bind=c, join_transaction_mode="create_savepoint") as session:
        return await _task_record(session, task)


async def test_pg_agent_receipt_evidence_pin_returns_one_output_with_cross_task_support(
    native_rows: tuple[AsyncConnection, TaskDeliverableRows],
) -> None:
    c, f = native_rows
    result = await read_rows(c, f, extra_support=True)
    assert len(result.deliverables) == 1
    item = result.deliverables[0]
    assert (item.artifact_id, item.artifact_version, item.evidence_id, item.relation_type) == (
        f.output,
        1,
        f.proof_id,
        "agent_result",
    )
    assert item.delivery_status == "delivered"


@pytest.mark.parametrize(
    "fault",
    [
        "op_task",
        "op_tenant",
        "receipt_task",
        "receipt_evidence",
        "receipt_output",
        "receipt_version",
        "receipt_checksum",
        "proof_task",
        "proof_scope",
        "proof_output",
        "link_revoked",
    ],
)
async def test_pg_query_rejects_unrelated_or_mismatched_agent_metadata(
    native_rows: tuple[AsyncConnection, TaskDeliverableRows],
    fault: str,
) -> None:
    c, f = native_rows
    if fault == "op_task":
        f.operation["task_id"] = uuid4()
    elif fault == "op_tenant":
        f.operation["tenant_id"] = uuid4()
    elif fault.startswith("receipt_"):
        key = {
            "receipt_task": "task_id",
            "receipt_evidence": "evidence_id",
            "receipt_output": "output_artifact_id",
            "receipt_version": "output_artifact_version",
            "receipt_checksum": "output_checksum",
        }[fault]
        f.operation["external_receipt"][key] = 2 if fault == "receipt_version" else str(uuid4())
    elif fault == "proof_task":
        f.evidence["verification_details"]["task_id"] = str(uuid4())
    elif fault == "proof_scope":
        f.evidence["workspace_id"] = uuid4()
    elif fault == "proof_output":
        f.evidence["verification_details"]["output"]["artifact_id"] = str(uuid4())
    else:
        f.link["status"] = "revoked"
    assert (await read_rows(c, f)).deliverables == ()


@pytest.mark.parametrize("legacy", [False, True])
async def test_pg_m2_and_agent_compensation_show_original_abandoned_result(
    native_rows: tuple[AsyncConnection, TaskDeliverableRows],
    legacy: bool,
) -> None:
    c, f = native_rows
    f.operation["state"] = "compensated"
    action = "abandon_agent_delivery"
    if legacy:
        action = "abandon_verification_delivery"
        f.delivery["relation_type"] = f.link["relation_type"] = "verification_result"
        f.operation["operation_type"] = "inspect_artifact"
    record = await read_rows(c, f, compensation=action)
    assert len(record.deliverables) == 1
    assert record.deliverables[0].delivery_status == "abandoned"
    assert record.deliverables[0].compensation_operation_id is not None


async def test_pg_other_compensation_action_cannot_abandon_agent_result(
    native_rows: tuple[AsyncConnection, TaskDeliverableRows],
) -> None:
    c, f = native_rows
    f.operation["state"] = "compensated"
    record = await read_rows(c, f, compensation="abandon_verification_delivery")
    assert len(record.deliverables) == 1
    assert record.deliverables[0].delivery_status == "delivered"
    assert record.deliverables[0].compensation_operation_id is None
