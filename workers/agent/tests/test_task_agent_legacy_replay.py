"""Replay actual prior M3 software History; never re-record or fabricate an old command."""

import hashlib
import json
from pathlib import Path

import pytest
from gridcrew_temporal_workflows import DATA_CONVERTER, DigitalEmployeeTaskWorkflow
from temporalio.client import WorkflowHistory
from temporalio.worker import Replayer

FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "m3_history"


@pytest.mark.parametrize("case", ["success", "cancel"])
async def test_current_task_replays_pre_step_admission_history_without_io(case: str) -> None:
    manifest = json.loads((FIXTURES / "before_step_admission_manifest.json").read_text())
    entry = next(e for e in manifest["histories"] if e["software_case"] == case)
    path = FIXTURES / entry["file"]
    raw = path.read_bytes()
    assert len(raw) == entry["bytes"]
    assert hashlib.sha256(raw).hexdigest() == entry["sha256"]
    history = WorkflowHistory.from_json("prior-m3-" + case, raw.decode())
    assert len(history.events) == entry["event_count"]
    steps = [
        e.activity_task_scheduled_event_attributes
        for e in history.events
        if e.HasField("activity_task_scheduled_event_attributes")
        and e.activity_task_scheduled_event_attributes.activity_type.name
        == "gridcrew.task.agent.execute_step.v1"
    ]
    assert steps and all(e.retry_policy.maximum_attempts == 4 for e in steps)
    markers = [
        e.marker_recorded_event_attributes.details
        for e in history.events
        if e.HasField("marker_recorded_event_attributes")
    ]
    assert "m3-task-agent-readonly-budgets-v1" not in str(markers)
    assert "m3-task-agent-native-cancel-race-v1" not in str(markers)
    await Replayer(
        workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER
    ).replay_workflow(history)
