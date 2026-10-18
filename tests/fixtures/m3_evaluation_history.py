"""Archived real synthetic History and explicit SDK transport/description doubles."""

import asyncio
import hashlib
import os
from collections.abc import AsyncIterator, Callable
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from gridcrew_contracts.evaluation_native import EvaluationNativeRun, EvaluationNativeTarget
from gridcrew_contracts.execution import TaskWorkflowResult
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
from gridcrew_temporal_workflows.model_execution import COGNITIVE_ACTIVITY_NAME
from temporalio.api.history.v1 import HistoryEvent
from temporalio.api.workflowservice.v1 import DescribeWorkflowExecutionResponse
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowHistory


async def read_native_task_source(
    client: Client, workflow_id: str, run_id: str, inputs: ModelCallInputs, build: str
) -> EvaluationNativeRun:
    c = inputs.context
    assert c.scope.organization_id is not None and c.scope.workspace_id is not None
    source = await TemporalEvaluationHistoryReader(client).read_run(
        EvaluationNativeTarget(
            tenant_id=c.scope.tenant_id,
            task_id=c.owner_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            execution_principal_id=c.actor_principal_id,
            namespace=client.namespace,
            workflow_id=workflow_id,
            run_id=run_id,
            run_generation=c.run_generation,
            workflow_build_id=build,
            input_digest=c.input_digest,
            input_revision=c.input_revision,
            release_checksum=c.release.checksum,
        )
    )
    destination = os.environ.get("GRIDCREW_M3_EVALUATION_NATIVE_DIR")
    if destination:

        def save() -> None:
            directory = Path(destination)
            directory.mkdir(parents=True, exist_ok=True)
            key = hashlib.sha256(f"{workflow_id}/{run_id}".encode()).hexdigest()
            (directory / f"{key}.json").write_text(source.model_dump_json(indent=2) + "\n")

        await asyncio.to_thread(save)
    return source


class HistoryFixture:
    def __init__(self) -> None:
        self.namespace = "software-history-transport"
        self.data_converter = DATA_CONVERTER
        self.calls: list[str] = []
        self.after_history: Callable[[], None] | None = None
        self.read_error: BaseException | None = None
        self.events: list[HistoryEvent]
        self.target: EvaluationNativeTarget
        self.description: SimpleNamespace
        self.reader: TemporalEvaluationHistoryReader

    @classmethod
    async def create(cls) -> "HistoryFixture":
        f = cls()
        raw = await asyncio.to_thread(
            Path(
                "tests/fixtures/m3_history/task_agent_before_step_admission_success.json"
            ).read_text
        )
        f.events = list(WorkflowHistory.from_json("software", raw).events)
        result = (
            await DATA_CONVERTER.decode(
                f.events[-1].workflow_execution_completed_event_attributes.result.payloads,
                [TaskWorkflowResult],
            )
        )[0]
        model = next(
            e.activity_task_scheduled_event_attributes.input
            for e in f.events
            if e.HasField("activity_task_scheduled_event_attributes")
            and e.activity_task_scheduled_event_attributes.activity_type.name
            == COGNITIVE_ACTIVITY_NAME
        )
        inputs = (await DATA_CONVERTER.decode(model.payloads, [ModelCallInputs]))[0]
        c = inputs.context
        assert c.scope.organization_id is not None and c.scope.workspace_id is not None
        f.target = EvaluationNativeTarget(
            tenant_id=c.scope.tenant_id,
            task_id=c.owner_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            execution_principal_id=c.actor_principal_id,
            namespace=f.namespace,
            workflow_id=result.workflow_id,
            run_id=result.run_id,
            run_generation=1,
            workflow_build_id="software-expected-contract-build",
            input_digest=c.input_digest,
            release_checksum=c.release.checksum,
        )
        f.description = SimpleNamespace(
            namespace=f.namespace,
            id=result.workflow_id,
            run_id=result.run_id,
            workflow_type="DigitalEmployeeTaskWorkflow",
            task_queue="gridcrew.execution.workflow.v1",
            history_length=len(f.events),
            start_time=f.events[0].event_time.ToDatetime(tzinfo=UTC),
            close_time=f.events[-1].event_time.ToDatetime(tzinfo=UTC),
            status=WorkflowExecutionStatus.COMPLETED,
            raw_description=DescribeWorkflowExecutionResponse(),
        )
        f.reader = TemporalEvaluationHistoryReader(cast(Client, f))
        return f

    def get_workflow_handle(self, identity: str, *, run_id: str) -> "HistoryFixture":
        self.calls.append("handle")
        self.requested = identity, run_id
        return self

    async def describe(self, **_: Any) -> Any:
        self.calls.append("describe")
        return self.description

    async def fetch_history_events(self, **args: Any) -> AsyncIterator[HistoryEvent]:
        self.calls.append("history")
        assert args["wait_new_event"] is False and args["page_size"] == 128
        for event in self.events:
            yield event
            if self.read_error is not None:
                raise self.read_error
        if self.after_history is not None:
            self.after_history()
