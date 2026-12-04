"""Actual archived native History with explicit SDK transport/description ports."""

import hashlib
import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from gridcrew_contracts.evaluation_approvals import HistoricalNativeApproval
from gridcrew_contracts.evaluation_native import EvaluationNativeRun, NativeStepFact
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.evaluation_approvals import TemporalHistoricalApprovalReader
from temporalio.api.history.v1 import HistoryEvent
from temporalio.api.workflowservice.v1 import DescribeWorkflowExecutionResponse
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowHistory

DIRECTORY = Path("tests/fixtures/m3_history/approval_result_20261019")


def history_hash(events: list[HistoryEvent]) -> tuple[str, int]:
    digest, size = hashlib.sha256(b"gridcrew.native.events.v1\0"), 0
    for event in events:
        raw = event.SerializeToString(deterministic=True)
        digest.update(len(raw).to_bytes(4, "big") + raw)
        size += len(raw)
    return digest.hexdigest(), size


class HistoryPort:
    def __init__(
        self,
        owner: "ApprovalHistoryFixture",
        identity: str,
        run: str,
        name: str,
        events: list[HistoryEvent],
    ) -> None:
        self.owner, self.events, self.name = owner, events, name
        self.after_history: Callable[[], None] | None = None
        self.error: BaseException | None = None
        self.descriptions = 0
        self.description = SimpleNamespace(
            namespace=owner.namespace,
            id=identity,
            run_id=run,
            workflow_type=TASK_WORKFLOW_NAME if name == "parent" else APPROVAL_WORKFLOW_NAME,
            task_queue=TASK_WORKFLOW_TASK_QUEUE,
            status=WorkflowExecutionStatus.COMPLETED,
            history_length=len(events),
            start_time=events[0].event_time.ToDatetime(tzinfo=UTC),
            close_time=events[-1].event_time.ToDatetime(tzinfo=UTC),
            raw_description=DescribeWorkflowExecutionResponse(),
        )

    async def describe(self, **_: Any) -> Any:
        self.owner.calls.append(self.name + ":describe")
        self.descriptions += 1
        return self.description

    async def fetch_history_events(self, **kwargs: Any) -> AsyncIterator[HistoryEvent]:
        self.owner.calls.append(self.name + ":history")
        assert kwargs["wait_new_event"] is False and kwargs["page_size"] == 128
        if self.error is not None:
            raise self.error
        for event in self.events:
            yield event
        if self.after_history:
            self.after_history()


class ApprovalHistoryFixture:
    native: EvaluationNativeRun
    frame: TaskAgentApprovalWorkflowInput
    request: TaskAgentStepRequest
    parent: HistoryPort
    child: HistoryPort
    reader: TemporalHistoricalApprovalReader

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.data_converter = DATA_CONVERTER
        self.namespace = ""

    @classmethod
    async def create(cls) -> "ApprovalHistoryFixture":
        self = cls()
        manifest = json.loads((DIRECTORY / "manifest.json").read_text())
        for item in manifest["files"]:
            data = (DIRECTORY / item["path"]).read_bytes()
            assert len(data) == item["bytes"] and hashlib.sha256(data).hexdigest() == item["sha256"]
        self.native = EvaluationNativeRun.model_validate_json(
            (DIRECTORY / "native.json").read_bytes()
        )
        self.namespace = self.native.target.namespace
        self.request = next(
            a.fact.request
            for a in self.native.activities
            if isinstance(a.fact, NativeStepFact) and a.fact.request.step.step_key == "publish"
        )
        assert self.request.approval is not None
        child = list(
            WorkflowHistory.from_json("child", (DIRECTORY / "child.json").read_text()).events
        )
        self.frame = (
            await DATA_CONVERTER.decode(
                child[0].workflow_execution_started_event_attributes.input.payloads,
                [TaskAgentApprovalWorkflowInput],
            )
        )[0]
        self.parent = HistoryPort(
            self,
            self.native.target.workflow_id,
            self.native.target.run_id,
            "parent",
            list(
                WorkflowHistory.from_json("parent", (DIRECTORY / "parent.json").read_text()).events
            ),
        )
        self.child = HistoryPort(
            self, self.frame.child_workflow_id, self.request.approval.child_run_id, "child", child
        )
        ids = self.child.description.raw_description.workflow_execution_info.parent_execution
        ids.workflow_id, ids.run_id = self.native.target.workflow_id, self.native.target.run_id
        self.reader = TemporalHistoricalApprovalReader(cast(Client, self))
        return self

    def get_workflow_handle(self, identity: str, *, run_id: str) -> HistoryPort:
        self.calls.append("handle")
        for port in (self.parent, self.child):
            if (port.description.id, port.description.run_id) == (identity, run_id):
                return port
        raise AssertionError("Reader must use exact archived parent and child Runs")

    def refresh_parent(self) -> None:
        checksum, size = history_hash(self.parent.events)
        self.native = self.native.model_copy(
            update={"history_checksum": checksum, "history_bytes": size}
        )

    async def read(self) -> HistoricalNativeApproval:
        return await self.reader.read_approval(self.native, self.request, self.frame)
