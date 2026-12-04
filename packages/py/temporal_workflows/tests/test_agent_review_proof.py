"""Real review verifier with explicit SDK transport, activity, SQL and IAM doubles."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentPlanAdmission
from gridcrew_contracts.task_agent_review import task_agent_review_checksum
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.review_agent_execution import TemporalTaskAgentReviewVerifier
from gridcrew_temporal_workflows.task_agent import REVIEW_ADMISSION_QUERY, REVIEW_INPUT
from temporalio import activity
from temporalio.api.common.v1 import Payload
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition

from tests.fixtures.m3_approval_replan import ReviewFixture


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "no_activity",
        "local",
        "cancel",
        "shutdown",
        "attempt",
        "run",
        "queue",
        "type",
        "timeout",
        "retry",
        "query_hash",
        "generation",
        "query_deadline",
        "query_cancel",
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
        "missing_completion",
        "child_input",
        "outcome",
        "pause_time",
        "resume_time",
        "unavailable",
    ],
)
async def test_review_requires_exact_current_activity_and_completed_negative_child(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await ReviewFixture.create(monkeypatch)
    r = await f.returned()
    b, frame = f.frame.parent, f.frame
    info = SimpleNamespace(
        is_local=False,
        task_token=b"synthetic",
        attempt=1,
        activity_type=REVIEW_INPUT,
        task_queue=TASK_CONTROL_TASK_QUEUE,
        namespace=b.namespace,
        workflow_namespace=b.namespace,
        workflow_id=b.workflow_id,
        workflow_run_id=b.run_id,
        workflow_type=TASK_WORKFLOW_NAME,
        activity_id="review-input",
        start_to_close_timeout=timedelta(seconds=10),
        schedule_to_close_timeout=timedelta(seconds=30),
        heartbeat_timeout=timedelta(seconds=5),
        retry_policy=SimpleNamespace(maximum_attempts=3),
    )
    for key, fn in {
        "in_activity": lambda: change != "no_activity",
        "info": lambda: info,
        "is_cancelled": lambda: change == "cancel",
        "is_worker_shutdown": lambda: change == "shutdown",
    }.items():
        monkeypatch.setattr(activity, key, fn)
    state = TaskAgentPlanAdmission(
        request_checksum=task_agent_review_checksum(r),
        activity_id=info.activity_id,
        workflow_build_id=b.workflow_build_id,
        run_generation=b.run_generation,
        deadline=r.deadline,
        cancel_requested=False,
    )
    pending = SimpleNamespace(
        activity_id=info.activity_id,
        activity_type=SimpleNamespace(name=REVIEW_INPUT),
        attempt=1,
        maximum_attempts=3,
        paused=False,
        state=PendingActivityState.PENDING_ACTIVITY_STATE_STARTED,
    )
    parent = SimpleNamespace(
        namespace=b.namespace,
        id=b.workflow_id,
        run_id=b.run_id,
        workflow_type=TASK_WORKFLOW_NAME,
        task_queue=TASK_WORKFLOW_TASK_QUEUE,
        status=WorkflowExecutionStatus.RUNNING,
        raw_description=SimpleNamespace(pending_activities=[pending]),
    )
    child = SimpleNamespace(
        namespace=b.namespace,
        id=frame.child_workflow_id,
        run_id=r.child_run_id,
        workflow_type=APPROVAL_WORKFLOW_NAME,
        task_queue=TASK_WORKFLOW_TASK_QUEUE,
        status=WorkflowExecutionStatus.COMPLETED,
        raw_description=SimpleNamespace(
            workflow_execution_info=SimpleNamespace(
                parent_execution=SimpleNamespace(workflow_id=b.workflow_id, run_id=b.run_id)
            )
        ),
    )
    events = [HistoryEvent(event_id=i) for i in range(1, 9)]
    events[1].workflow_task_started_event_attributes.identity = "synthetic-worker"
    events[1].event_time.FromDatetime(r.paused_at)
    events[2].workflow_task_completed_event_attributes.started_event_id = 2
    events[2].workflow_task_completed_event_attributes.worker_version.build_id = b.workflow_build_id
    init = events[3].start_child_workflow_execution_initiated_event_attributes
    init.workflow_id, init.workflow_type.name, init.task_queue.name = (
        frame.child_workflow_id,
        APPROVAL_WORKFLOW_NAME,
        TASK_WORKFLOW_TASK_QUEUE,
    )
    init.workflow_task_completed_event_id = 3
    init.input.payloads.extend(await DATA_CONVERTER.encode([frame]))
    done = events[4].child_workflow_execution_completed_event_attributes
    done.initiated_event_id = 4
    done.workflow_execution.workflow_id, done.workflow_execution.run_id = (
        frame.child_workflow_id,
        r.child_run_id,
    )
    done.result.payloads.extend(await DATA_CONVERTER.encode([r.outcome]))
    events[4].event_time.FromDatetime(r.outcome.decided_at)
    events[5].workflow_task_started_event_attributes.identity = "synthetic-worker"
    events[5].event_time.FromDatetime(r.resumed_at)
    events[6].workflow_task_completed_event_attributes.started_event_id = 6
    events[6].workflow_task_completed_event_attributes.worker_version.build_id = b.workflow_build_id
    scheduled = events[7].activity_task_scheduled_event_attributes
    scheduled.activity_id, scheduled.activity_type.name, scheduled.task_queue.name = (
        info.activity_id,
        REVIEW_INPUT,
        TASK_CONTROL_TASK_QUEUE,
    )
    scheduled.workflow_task_completed_event_id = 7
    scheduled.input.payloads.extend(await DATA_CONVERTER.encode([r]))
    if change == "local":
        info.is_local = True
    elif change == "attempt":
        info.attempt = 4
    elif change == "run":
        info.workflow_run_id = "other-run"
    elif change == "queue":
        info.task_queue = "other-queue"
    elif change == "type":
        info.activity_type = "other-activity"
    elif change == "timeout":
        info.start_to_close_timeout = timedelta(seconds=11)
    elif change == "retry":
        info.retry_policy.maximum_attempts = 4
    elif change == "query_hash":
        state = state.model_copy(update={"request_checksum": "f" * 64})
    elif change == "generation":
        state = state.model_copy(update={"run_generation": 2})
    elif change == "query_deadline":
        state = state.model_copy(update={"deadline": r.deadline + timedelta(seconds=1)})
    elif change == "query_cancel":
        state = state.model_copy(update={"cancel_requested": True})
    elif change == "parent_closed":
        parent.status = WorkflowExecutionStatus.CANCELED
    elif change == "pending_missing":
        parent.raw_description.pending_activities.clear()
    elif change == "pending_attempt":
        pending.attempt = 2
    elif change == "pending_paused":
        pending.paused = True
    elif change == "worker_build":
        events[6].workflow_task_completed_event_attributes.worker_version.build_id = "other-build"
    elif change == "missing_worker_build":
        events[6].workflow_task_completed_event_attributes.worker_version.build_id = ""
    elif change == "oversize_worker_build":
        events[6].workflow_task_completed_event_attributes.worker_version.build_id = "x" * 257
    elif change == "scheduled_queue":
        scheduled.task_queue.name = "other-queue"
    elif change == "scheduled_payload":
        scheduled.input.payloads.clear()
    elif change == "duplicate":
        events.append(events[0])
    elif change == "history_bytes":
        events[0].workflow_execution_started_event_attributes.input.payloads.append(
            Payload(data=b"x" * (4 * 1024 * 1024))
        )
    elif change == "history_count":
        events.extend(HistoryEvent(event_id=i) for i in range(9, 4100))
    elif change == "child_running":
        child.status = WorkflowExecutionStatus.RUNNING
    elif change == "child_parent":
        child.raw_description.workflow_execution_info.parent_execution.run_id = "other-parent"
    elif change == "child_run":
        done.workflow_execution.run_id = "other-run"
    elif change == "child_type":
        child.workflow_type = "other-workflow"
    elif change == "child_queue":
        child.task_queue = "other-queue"
    elif change == "missing_completion":
        events[4].ClearField("child_workflow_execution_completed_event_attributes")
    elif change == "child_input":
        init.input.payloads.clear()
    elif change == "outcome":
        done.result.payloads.clear()
        done.result.payloads.extend(
            await DATA_CONVERTER.encode([r.outcome.model_copy(update={"decision": "approved"})])
        )
    elif change == "pause_time":
        events[1].event_time.FromDatetime(r.paused_at + timedelta(microseconds=1))
    elif change == "resume_time":
        events[5].event_time.FromDatetime(r.resumed_at + timedelta(microseconds=1))

    class Handle:
        def __init__(self, is_parent: bool) -> None:
            self.parent = is_parent

        async def query(self, name: str, **kw: Any) -> TaskAgentPlanAdmission:
            assert self.parent and name == REVIEW_ADMISSION_QUERY
            assert kw["reject_condition"] is QueryRejectCondition.NOT_OPEN
            if change == "unavailable":
                raise TimeoutError
            return state

        async def describe(self, **_: Any) -> Any:
            return parent if self.parent else child

        async def fetch_history_events(self, **_: Any):  # type: ignore[no-untyped-def]
            for event in events:
                yield event

    client = SimpleNamespace(
        namespace=b.namespace,
        data_converter=DATA_CONVERTER,
        get_workflow_handle=lambda workflow_id, **kw: Handle(workflow_id == b.workflow_id),
    )
    verifier = TemporalTaskAgentReviewVerifier(cast(Client, client))
    if change in {"none", "worker_build"}:
        await verifier.verify(b, r)
    else:
        with pytest.raises(ModelExecutionProofRejected):
            await verifier.verify(b, r)
