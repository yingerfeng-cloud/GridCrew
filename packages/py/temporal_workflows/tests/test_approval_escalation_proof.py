"""Real escalation verifier; SDK transport and Activity context are explicit boundaries."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentPlanAdmission
from gridcrew_contracts.task_agent_escalation import task_agent_escalation_checksum
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.approval_escalation import TemporalApprovalEscalationVerifier
from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import ESCALATE_APPROVAL, ESCALATION_ADMISSION_QUERY
from temporalio import activity
from temporalio.api.common.v1 import Payload
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition

from tests.fixtures.m3_approval_escalation import EscalationFixture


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
        "query_generation",
        "query_cancel",
        "query_deadline",
        "parent_closed",
        "pending_missing",
        "pending_attempt",
        "pending_paused",
        "worker_build",
        "missing_worker_build",
        "oversize_worker_build",
        "first_build",
        "missing_first_build",
        "scheduled_queue",
        "scheduled_payload",
        "source_meta",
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
        "wrong_outcome",
        "outcome_hash",
        "pause_time",
        "selected_time",
        "unavailable",
    ],
)
async def test_escalation_requires_actual_first_timeout_current_pending_activity_and_exact_history(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await EscalationFixture.create(monkeypatch)
    r = await f.timed_out(monkeypatch)
    b, frame = r.source.parent, r.source
    info = SimpleNamespace(
        is_local=False,
        task_token=b"synthetic",
        attempt=1,
        activity_type=ESCALATE_APPROVAL,
        task_queue=TASK_CONTROL_TASK_QUEUE,
        namespace=b.namespace,
        workflow_namespace=b.namespace,
        workflow_id=b.workflow_id,
        workflow_run_id=b.run_id,
        workflow_type=TASK_WORKFLOW_NAME,
        activity_id="prepare-escalation",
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
        request_checksum=task_agent_escalation_checksum(r),
        activity_id=info.activity_id,
        workflow_build_id=b.workflow_build_id,
        run_generation=b.run_generation,
        deadline=r.control_deadline,
        cancel_requested=False,
    )
    pending = SimpleNamespace(
        activity_id=info.activity_id,
        activity_type=SimpleNamespace(name=ESCALATE_APPROVAL),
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
    events[5].event_time.FromDatetime(r.selected_at)
    events[6].workflow_task_completed_event_attributes.started_event_id = 6
    events[6].workflow_task_completed_event_attributes.worker_version.build_id = b.workflow_build_id
    scheduled = events[7].activity_task_scheduled_event_attributes
    scheduled.activity_id, scheduled.activity_type.name, scheduled.task_queue.name = (
        info.activity_id,
        ESCALATE_APPROVAL,
        TASK_CONTROL_TASK_QUEUE,
    )
    scheduled.workflow_task_completed_event_id = 7
    scheduled.input.payloads.extend(await DATA_CONVERTER.encode([r]))
    if change == "local":
        info.is_local = True
    elif change == "attempt":
        info.attempt = 4
    elif change == "run":
        info.workflow_run_id = "another-run"
    elif change == "queue":
        info.task_queue = "another-queue"
    elif change == "type":
        info.activity_type = "another-type"
    elif change == "timeout":
        info.heartbeat_timeout = timedelta(seconds=6)
    elif change == "retry":
        info.retry_policy.maximum_attempts = 4
    elif change == "query_hash":
        state = state.model_copy(update={"request_checksum": "f" * 64})
    elif change == "query_generation":
        state = state.model_copy(update={"run_generation": 2})
    elif change == "query_cancel":
        state = state.model_copy(update={"cancel_requested": True})
    elif change == "query_deadline":
        state = state.model_copy(update={"deadline": r.control_deadline + timedelta(seconds=1)})
    elif change == "parent_closed":
        parent.status = WorkflowExecutionStatus.CANCELED
    elif change == "pending_missing":
        parent.raw_description.pending_activities.clear()
    elif change == "pending_attempt":
        pending.attempt = 2
    elif change == "pending_paused":
        pending.paused = True
    elif change == "worker_build":
        events[6].workflow_task_completed_event_attributes.worker_version.build_id = "another-build"
    elif change == "missing_worker_build":
        events[6].workflow_task_completed_event_attributes.worker_version.build_id = ""
    elif change == "oversize_worker_build":
        events[6].workflow_task_completed_event_attributes.worker_version.build_id = "x" * 257
    elif change == "first_build":
        events[2].workflow_task_completed_event_attributes.worker_version.build_id = "another-build"
    elif change == "missing_first_build":
        events[2].workflow_task_completed_event_attributes.worker_version.build_id = ""
    elif change == "scheduled_queue":
        scheduled.task_queue.name = "another-queue"
    elif change == "scheduled_payload":
        scheduled.input.payloads.clear()
    elif change == "source_meta":
        changed = frame.model_copy(update={"trace_id": "another-source-metadata"})
        init.input.payloads.clear()
        init.input.payloads.extend(await DATA_CONVERTER.encode([changed]))
        scheduled.input.payloads.clear()
        scheduled.input.payloads.extend(
            await DATA_CONVERTER.encode([r.model_copy(update={"source": changed})])
        )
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
        child.raw_description.workflow_execution_info.parent_execution.run_id = "another-parent"
    elif change == "child_run":
        done.workflow_execution.run_id = "another-child"
    elif change == "child_type":
        child.workflow_type = "another-type"
    elif change == "child_queue":
        child.task_queue = "another-queue"
    elif change == "missing_completion":
        events[4].ClearField("child_workflow_execution_completed_event_attributes")
    elif change == "child_input":
        init.input.payloads.clear()
    elif change == "wrong_outcome":
        done.result.payloads.clear()
        done.result.payloads.extend(
            await DATA_CONVERTER.encode([r.outcome.model_copy(update={"decision": "approved"})])
        )
    elif change == "outcome_hash":
        done.result.payloads.clear()
        done.result.payloads.extend(
            await DATA_CONVERTER.encode([r.outcome.model_copy(update={"subject_digest": "e" * 64})])
        )
    elif change == "pause_time":
        events[1].event_time.FromDatetime(r.paused_at + timedelta(microseconds=1))
    elif change == "selected_time":
        events[5].event_time.FromDatetime(r.selected_at + timedelta(microseconds=1))

    class Handle:
        def __init__(self, is_parent: bool) -> None:
            self.parent = is_parent

        async def query(self, name: str, **kw: Any) -> TaskAgentPlanAdmission:
            assert (
                self.parent
                and name == ESCALATION_ADMISSION_QUERY
                and kw["reject_condition"] is QueryRejectCondition.NOT_OPEN
            )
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
    verifier = TemporalApprovalEscalationVerifier(cast(Client, client))
    if change in {"none", "worker_build", "first_build"}:
        await verifier.verify(b, r)
    else:
        with pytest.raises(ModelExecutionProofRejected):
            await verifier.verify(b, r)
