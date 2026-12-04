"""Strict offline replay of retained actual native rejection, never another live run."""

import hashlib
import json
from pathlib import Path

from gridcrew_temporal_workflows import DATA_CONVERTER, ScheduledEmployeeWorkflow
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowHistory
from temporalio.worker import Replayer


async def test_retained_native_stopped_occurrence_strictly_replays_without_new_side_effects() -> (
    None
):
    root = Path(__file__).parent / "fixtures/m3_schedule_stop_native"
    index = json.loads((root / "fixture-index.json").read_text())
    for ref in index["files"]:
        raw = (root / ref["file"]).read_bytes()
        assert len(raw) == ref["bytes"] and hashlib.sha256(raw).hexdigest() == ref["sha256"]
    result = json.loads((root / "native-results.json").read_text())
    assert result["server_version"] == "1.31.2"
    assert result["original_trigger_attempts"] == result["strict_replays"] == 1
    assert result["facts_before"] == result["facts_after"]
    assert all(value == 0 for value in result["new_task_budget_occurrence_facts"].values())
    history = WorkflowHistory.from_json(
        result["workflow_id"], (root / "native-stopped-occurrence.json").read_text()
    )
    assert history.events[-1].event_type == EventType.EVENT_TYPE_WORKFLOW_EXECUTION_FAILED
    failures = [
        e for e in history.events if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_FAILED
    ]
    assert len(failures) == 1
    failure = failures[0].activity_task_failed_event_attributes.failure.application_failure_info
    assert failure.type == "InvalidMutation" and failure.non_retryable
    replayer = Replayer(workflows=[ScheduledEmployeeWorkflow], data_converter=DATA_CONVERTER)
    await replayer.replay_workflow(history)
