"""Read-only replay of pre-S5-budget real histories; archival remains S6."""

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

from tests.integration.test_m2_task_delivery import _database_urls


@pytest.mark.integration
async def test_real_histories_before_s5_budget_and_order_markers_still_replay() -> None:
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
            history = await handle.fetch_history()
            raw = history.to_json()
            assert "m2-s5-task-activity-budgets-v1" not in raw
            assert "m2-s5-task-projection-order-v1" not in raw
            await replayer.replay_workflow(history)
            if approval_required:
                child_id = f"gc-approval-v1-{row.tenant_id.hex}-{row.task_id.hex}-r1"
                child_history = await client.get_workflow_handle(child_id).fetch_history()
                assert "m2-s5-approval-activity-budgets-v1" not in child_history.to_json()
                await replayer.replay_workflow(child_history)
    finally:
        await engine.dispose()
