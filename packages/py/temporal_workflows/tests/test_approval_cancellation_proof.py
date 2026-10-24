"""Actual negative-fact verifier with explicit SDK transport and database boundaries."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.approval_cancellation import TemporalApprovalCancellationVerifier
from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_COMPENSATE_ACTIVITY_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import COMPENSATE
from temporalio import activity
from temporalio.api.common.v1 import Payload
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition

from tests.fixtures.m3_approval_cancellation import cancellation_fixture


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "legacy",
        "no_activity",
        "local",
        "cancelled_activity",
        "shutdown",
        "attempt",
        "run",
        "queue",
        "type",
        "timeout",
        "retry_cap",
        "phase",
        "generation",
        "sequence",
        "parent_closed",
        "pending_missing",
        "pending_attempt",
        "pending_paused",
        "worker_build",
        "missing_worker_build",
        "oversize_worker_build",
        "scheduled_queue",
        "scheduled_payload",
        "duplicate",
        "history_bytes",
        "history_count",
        "child_running",
        "child_parent",
        "child_run",
        "child_type",
        "child_queue",
        "missing_cancel",
        "missing_time",
        "child_input",
        "unavailable",
    ],
)
async def test_current_compensation_and_actual_cancelled_child_are_both_required(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f, expected = await cancellation_fixture(monkeypatch)
    binding, request, frame = f.frame.parent, f.cleanup_request, f.frame
    name = TASK_COMPENSATE_ACTIVITY_NAME if change == "legacy" else COMPENSATE
    info = SimpleNamespace(
        is_local=False,
        task_token=b"synthetic",
        attempt=1,
        activity_type=name,
        task_queue=TASK_CONTROL_TASK_QUEUE,
        namespace=binding.namespace,
        workflow_namespace=binding.namespace,
        workflow_id=binding.workflow_id,
        workflow_run_id=binding.run_id,
        workflow_type=TASK_WORKFLOW_NAME,
        activity_id="synthetic-cleanup",
        start_to_close_timeout=timedelta(seconds=60),
        schedule_to_close_timeout=timedelta(seconds=600),
        heartbeat_timeout=timedelta(seconds=10),
        retry_policy=SimpleNamespace(maximum_attempts=6),
    )
    for key, fn in {
        "in_activity": lambda: change != "no_activity",
        "info": lambda: info,
        "is_cancelled": lambda: change == "cancelled_activity",
        "is_worker_shutdown": lambda: change == "shutdown",
    }.items():
        monkeypatch.setattr(activity, key, fn)
    state: dict[str, object] = {
        "phase": "compensating",
        "run_generation": 1,
        "projection_sequence": 5,
    }
    pending = SimpleNamespace(
        activity_id=info.activity_id,
        activity_type=SimpleNamespace(name=name),
        attempt=1,
        maximum_attempts=6,
        paused=False,
        state=PendingActivityState.PENDING_ACTIVITY_STATE_STARTED,
    )
    parent = SimpleNamespace(
        namespace=binding.namespace,
        id=binding.workflow_id,
        run_id=binding.run_id,
        workflow_type=TASK_WORKFLOW_NAME,
        task_queue=TASK_WORKFLOW_TASK_QUEUE,
        status=WorkflowExecutionStatus.RUNNING,
        raw_description=SimpleNamespace(pending_activities=[pending]),
    )
    child = SimpleNamespace(
        namespace=binding.namespace,
        id=frame.child_workflow_id,
        run_id="synthetic-child-run",
        workflow_type=APPROVAL_WORKFLOW_NAME,
        task_queue=TASK_WORKFLOW_TASK_QUEUE,
        status=WorkflowExecutionStatus.CANCELED,
        raw_description=SimpleNamespace(
            workflow_execution_info=SimpleNamespace(
                parent_execution=SimpleNamespace(
                    workflow_id=binding.workflow_id, run_id=binding.run_id
                )
            )
        ),
    )
    events = [HistoryEvent(event_id=i) for i in range(1, 8)]
    init = events[2].start_child_workflow_execution_initiated_event_attributes
    init.workflow_id = frame.child_workflow_id
    init.workflow_type.name, init.task_queue.name = APPROVAL_WORKFLOW_NAME, TASK_WORKFLOW_TASK_QUEUE
    init.input.payloads.extend(await DATA_CONVERTER.encode([frame]))
    end = events[3].child_workflow_execution_canceled_event_attributes
    end.initiated_event_id = 3
    end.workflow_execution.workflow_id, end.workflow_execution.run_id = (
        frame.child_workflow_id,
        child.run_id,
    )
    events[3].event_time.FromDatetime(expected.time)
    events[
        5
    ].workflow_task_completed_event_attributes.worker_version.build_id = binding.workflow_build_id
    scheduled = events[6].activity_task_scheduled_event_attributes
    scheduled.activity_id, scheduled.activity_type.name = info.activity_id, name
    scheduled.task_queue.name = TASK_CONTROL_TASK_QUEUE
    scheduled.workflow_task_completed_event_id = 6
    scheduled.input.payloads.extend(await DATA_CONVERTER.encode([request]))
    if change == "local":
        info.is_local = True
    elif change == "attempt":
        info.attempt = 7
    elif change == "run":
        info.workflow_run_id = "another-run"
    elif change == "queue":
        info.task_queue = "another-queue"
    elif change == "type":
        info.activity_type = "another-activity"
    elif change == "timeout":
        info.start_to_close_timeout = timedelta(seconds=61)
    elif change == "retry_cap":
        info.retry_policy.maximum_attempts = 7
    elif change == "phase":
        state["phase"] = "waiting_agent_approval"
    elif change == "generation":
        state["run_generation"] = 2
    elif change == "sequence":
        state["projection_sequence"] = 4
    elif change == "parent_closed":
        parent.status = WorkflowExecutionStatus.CANCELED
    elif change == "pending_missing":
        parent.raw_description.pending_activities.clear()
    elif change == "pending_attempt":
        pending.attempt = 2
    elif change == "pending_paused":
        pending.paused = True
    elif change == "worker_build":
        events[5].workflow_task_completed_event_attributes.worker_version.build_id = "another-build"
    elif change == "missing_worker_build":
        events[5].workflow_task_completed_event_attributes.worker_version.build_id = ""
    elif change == "oversize_worker_build":
        events[5].workflow_task_completed_event_attributes.worker_version.build_id = "x" * 257
    elif change == "scheduled_queue":
        scheduled.task_queue.name = "another-queue"
    elif change == "scheduled_payload":
        scheduled.input.payloads.clear()
        scheduled.input.payloads.extend(
            await DATA_CONVERTER.encode(
                [request.model_copy(update={"correlation_id": "another-call"})]
            )
        )
    elif change == "duplicate":
        events.append(events[0])
    elif change == "history_bytes":
        events[0].workflow_execution_started_event_attributes.input.payloads.append(
            Payload(data=b"x" * (4 * 1024 * 1024))
        )
    elif change == "history_count":
        events.extend(HistoryEvent(event_id=i) for i in range(8, 4098))
    elif change == "child_running":
        child.status = WorkflowExecutionStatus.RUNNING
    elif change == "child_parent":
        child.raw_description.workflow_execution_info.parent_execution.run_id = "another-parent"
    elif change == "child_run":
        end.workflow_execution.run_id = "another-child-run"
    elif change == "child_type":
        child.workflow_type = "another-workflow"
    elif change == "child_queue":
        child.task_queue = "another-queue"
    elif change == "missing_cancel":
        events[3].ClearField("child_workflow_execution_canceled_event_attributes")
    elif change == "missing_time":
        events[3].ClearField("event_time")
    elif change == "child_input":
        init.input.payloads.clear()
        init.input.payloads.extend(
            await DATA_CONVERTER.encode(
                [frame.model_copy(update={"correlation_id": "another-round"})]
            )
        )

    class Handle:
        def __init__(self, child_handle: bool) -> None:
            self.child_handle = child_handle

        async def query(self, name: str, **kw: Any) -> dict[str, object]:
            assert name == "state" and kw["reject_condition"] == QueryRejectCondition.NOT_OPEN
            if change == "unavailable":
                raise RuntimeError("Synthetic native service unavailable")
            return state

        async def describe(self, **kw: Any) -> Any:
            assert kw["rpc_timeout"] == timedelta(seconds=2)
            return child if self.child_handle else parent

        async def fetch_history_events(self, **kw: Any):  # type: ignore[no-untyped-def]
            assert not self.child_handle and kw["page_size"] == 100
            for event in events:
                yield event

    class Transport:
        namespace = binding.namespace
        data_converter = DATA_CONVERTER

        def get_workflow_handle(self, workflow_id: str, *, run_id: str) -> Handle:
            assert (workflow_id, run_id) in {
                (binding.workflow_id, binding.run_id),
                (frame.child_workflow_id, "synthetic-child-run"),
            }
            return Handle(workflow_id == frame.child_workflow_id)

    native = TemporalApprovalCancellationVerifier(cast(Client, Transport()))

    async def verify() -> None:
        await native.verify_task(binding, request)
        assert await native.cancelled_at(frame, "synthetic-child-run") == expected.time

    if change in {"none", "legacy", "worker_build"}:
        await verify()
    else:
        with pytest.raises(
            ModelExecutionProofRejected, match=r"approval\.cancellation\.native_proof"
        ):
            await verify()
