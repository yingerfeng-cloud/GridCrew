"""Read retained actual native histories offline against independently saved original commands."""

import hashlib
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_contracts import ScheduleSpecInput
from gridcrew_dispatcher.schedule_receipts import backfill_patch, observe_patch, trigger_patch
from gridcrew_persistence.schedules import _digest
from gridcrew_temporal_workflows import DATA_CONVERTER
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowHistory

ROOT = Path(__file__).parent / "fixtures/m3_schedule_patch_receipts"


class RetainedHistoryPort:
    """Public history reads substituted with untouched, hash-checked server originals."""

    data_converter = DATA_CONVERTER

    def __init__(self, mode: str) -> None:
        self.result = json.loads((ROOT / f"{mode}-native-results.json").read_text())
        self.namespace = self.result["namespace"]
        self.workflow_id = "temporal-sys-scheduler:" + self.result["temporal_schedule_id"]
        self.histories = {
            item["run_id"]: WorkflowHistory.from_json(
                self.workflow_id, (ROOT / (mode + "-" + item["file"])).read_text()
            )
            for item in self.result["histories"]
        }
        self.current = self.result["histories"][0]["run_id"]
        self.reads: list[str] = []

    def get_workflow_handle(self, identity: str, *, run_id: str | None = None) -> Any:
        assert identity == self.workflow_id
        port = self

        class Handle:
            async def describe(self, **kwargs: Any) -> Any:
                start = (
                    port.histories[port.current]
                    .events[0]
                    .workflow_execution_started_event_attributes
                )
                return SimpleNamespace(
                    id=start.workflow_id,
                    namespace=port.namespace,
                    workflow_type=start.workflow_type.name,
                    task_queue=start.task_queue.name,
                    status=WorkflowExecutionStatus.RUNNING,
                    run_id=port.current,
                    raw_description=SimpleNamespace(
                        workflow_execution_info=SimpleNamespace(
                            first_run_id=start.first_execution_run_id
                        )
                    ),
                )

            async def fetch_history_events(self, **kwargs: Any) -> Any:
                assert run_id is not None
                port.reads.append(run_id)
                for event in port.histories[run_id].events:
                    yield event

        return Handle()


@pytest.mark.parametrize("mode", ["direct", "continued"])
@pytest.mark.parametrize("operation", ["trigger", "backfill"])
async def test_retained_actual_native_patch_matches_its_original_command(
    mode: str, operation: str
) -> None:
    index = json.loads((ROOT / "fixture-index.json").read_text())
    for item in index["files"]:
        raw = (ROOT / item["file"]).read_bytes()
        assert len(raw) == item["bytes"] and hashlib.sha256(raw).hexdigest() == item["sha256"]
    port = RetainedHistoryPort(mode)
    command = next(c for c in port.result["commands"] if c["operation"] == operation)
    payload = command["original_payload"]
    assert _digest(payload) == command["original_payload_sha256"]
    assert payload["native_receipt_version"] == 1
    assert payload["workflow_input_version"] == 2
    assert payload["operation"] == operation
    spec = ScheduleSpecInput.model_validate(command["spec"])
    expected = (
        trigger_patch(datetime.fromisoformat(payload["nominal_at"]))
        if operation == "trigger"
        else backfill_patch(
            spec,
            datetime.fromisoformat(payload["start_at"]),
            datetime.fromisoformat(payload["end_at"]),
        )
    )
    assert await observe_patch(
        cast(Client, port),
        temporal_schedule_id=payload["temporal_schedule_id"],
        tenant_id=payload["tenant_id"],
        schedule_id=payload["schedule_id"],
        create_payload_hash=payload["create_payload_hash"],
        request_id=command["command_id"],
        expected=expected,
    )
    assert port.result["native_occurrence_actions"] == 1
    assert port.result["native_overlap_skips"] >= 1
    if mode == "continued" and operation == "trigger":
        assert len(port.reads) > 1
