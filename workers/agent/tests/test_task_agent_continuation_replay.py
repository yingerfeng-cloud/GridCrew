"""Replay archived real synthetic parent/child Runs without model or business I/O."""

import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from gridcrew_temporal_workflows import DATA_CONVERTER, DigitalEmployeeTaskWorkflow
from gridcrew_temporal_workflows.history import verify_continuation_histories
from temporalio.client import WorkflowHistory
from temporalio.worker import Replayer

from tests.m2_history_archive import assert_archive_safe

FIXTURES = (
    Path(__file__).resolve().parents[3] / "tests/fixtures/m3_history/input_continuation_20261017"
)


@pytest.mark.parametrize("case", ["complete", "cancel_registration", "duplicate_complete"])
async def test_archived_agent_continuation_preserves_native_source_and_replays_both_runs(
    case: str,
) -> None:
    def load() -> tuple[WorkflowHistory, WorkflowHistory]:
        manifest = json.loads((FIXTURES / "manifest.json").read_text())
        histories = []
        for label in ("parent", "child"):
            entry = next(e for e in manifest["histories"] if e["file"] == f"{case}_{label}.json")
            raw = (FIXTURES / entry["file"]).read_bytes()
            assert len(raw) == entry["bytes"] and hashlib.sha256(raw).hexdigest() == entry["sha256"]
            assert_archive_safe(json.loads(raw))
            history = WorkflowHistory.from_json(entry["workflow_id"], raw.decode())
            assert history.run_id == entry["run_id"] and len(history.events) == entry["event_count"]
            histories.append(history)
        return histories[0], histories[1]

    parent, child = await asyncio.to_thread(load)
    from gridcrew_contracts import TaskWorkflowInput

    request = (
        await DATA_CONVERTER.decode(
            child.events[0].workflow_execution_started_event_attributes.input.payloads,
            [TaskWorkflowInput],
        )
    )[0]
    proof = await verify_continuation_histories(
        parent,
        child,
        workflow_id=child.workflow_id,
        parent_run_id=parent.run_id,
        run_id=child.run_id,
        tenant_id=request.tenant_id,
        task_id=request.task_id,
    )
    assert proof.run_generation == 2 and proof.request.agent_continuation is not None
    replayer = Replayer(workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER)
    await replayer.replay_workflow(parent)
    await replayer.replay_workflow(child)
