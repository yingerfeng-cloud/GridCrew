"""Strict pre-S5 Replay from retained histories or exact S4 native reproduction."""

from __future__ import annotations

import os

import pytest
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client
from temporalio.worker import Replayer

from scripts.m2_verification_scope import VERIFICATION_PROJECT
from tests.integration.test_m2_task_delivery import _database_urls
from tests.m2_history_archive import native_patch_ids
from tests.m2_legacy_history_archive import FORBIDDEN_PATCHES, capture_legacy_archive


async def replay_reproduced_pre_budget_histories(monkeypatch: pytest.MonkeyPatch) -> None:
    """All original success/approval/cancel paths for a genuinely empty S7 source."""
    from tests.integration.m2_legacy_history_producer import reproduce_legacy_histories

    records = await reproduce_legacy_histories(monkeypatch)
    replayer = Replayer(
        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
        data_converter=DATA_CONVERTER,
    )
    assert len(records) == 3
    for record in records:
        for history in record["histories"]:
            assert not native_patch_ids(history).intersection(FORBIDDEN_PATCHES)
            await replayer.replay_workflow(history)
    capture_legacy_archive(records)


@pytest.mark.integration
async def test_real_histories_before_s5_budget_and_order_markers_still_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verification_project = os.environ.get("GRIDCREW_M2_VERIFICATION_PROJECT")
    if verification_project is not None:
        if not VERIFICATION_PROJECT.fullmatch(verification_project):
            raise RuntimeError("S7 legacy Replay requires the exact owned verification project")
        await replay_reproduced_pre_budget_histories(monkeypatch)
        return
    _, application_url = _database_urls()
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.skip("real Temporal endpoint required")
    engine = create_async_engine(application_url)
    client = await Client.connect(address, data_converter=DATA_CONVERTER)
    replayer = Replayer(
        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
        data_converter=DATA_CONVERTER,
    )
    try:
        async with engine.connect() as connection:
            samples = []
            for approval_required, close_status in (
                (False, "completed"),
                (True, "completed"),
                (False, "cancelled"),
            ):
                row = (
                    await connection.execute(
                        text(
                            "SELECT c.workflow_id, r.run_id, r.task_id, r.tenant_id "
                            "FROM workflow_execution_chains c JOIN workflow_execution_runs r "
                            "ON r.tenant_id=c.tenant_id AND r.task_id=c.task_id "
                            "JOIN tasks t ON t.tenant_id=r.tenant_id AND t.id=r.task_id "
                            "WHERE c.workflow_type='DigitalEmployeeTaskWorkflow' "
                            "AND r.close_status=:close_status "
                            "AND (t.input_manifest->>'require_approval')::boolean"
                            "=:approval_required "
                            "AND r.started_at < '2026-09-28T02:40:00Z'::timestamptz "
                            "ORDER BY r.started_at DESC LIMIT 1"
                        ),
                        {"close_status": close_status, "approval_required": approval_required},
                    )
                ).one()
                samples.append((row, approval_required))
        for row, approval_required in samples:
            handle = client.get_workflow_handle(row.workflow_id, run_id=row.run_id)
            description = await handle.describe()
            assert description.id == row.workflow_id and description.run_id == row.run_id
            assert description.close_time is not None
            assert description.status is not None
            history = await handle.fetch_history()
            assert not native_patch_ids(history).intersection(FORBIDDEN_PATCHES)
            await replayer.replay_workflow(history)
            if approval_required:
                child_id = f"gc-approval-v1-{row.tenant_id.hex}-{row.task_id.hex}-r1"
                child_history = await client.get_workflow_handle(child_id).fetch_history()
                assert not native_patch_ids(child_history).intersection(FORBIDDEN_PATCHES)
                await replayer.replay_workflow(child_history)
    finally:
        await engine.dispose()
