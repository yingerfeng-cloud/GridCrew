"""Native child/parent admission rejects unrelated executions and stale round frames."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_contracts.model_execution import (
    ModelExecutionProofRejected,
    NativeObservationUnavailable,
)
from gridcrew_contracts.task_agent_approval_round import (
    ApprovalRoundPhase,
    TaskAgentApprovalRoundAdmission,
    agent_approval_round_checksum,
)
from gridcrew_temporal_workflows.agent_approval_execution import (
    TemporalTaskAgentApprovalRoundVerifier,
)
from gridcrew_temporal_workflows.constants import (
    APPROVAL_BEGIN_ACTIVITY_NAME,
    APPROVAL_WORKFLOW_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from temporalio import activity
from temporalio.api.common.v1 import ActivityType, WorkflowExecution
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.api.workflow.v1 import (
    PendingActivityInfo,
    PendingChildExecutionInfo,
    WorkflowExecutionInfo,
)
from temporalio.api.workflowservice.v1 import DescribeWorkflowExecutionResponse
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

from tests.fixtures.m3_approval_round import ApprovalRoundFixture


async def native_host(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, ...]:
    f = await ApprovalRoundFixture.create(monkeypatch)
    frame = f.frame
    info = SimpleNamespace(
        is_local=False,
        task_token=b"synthetic",
        workflow_type=APPROVAL_WORKFLOW_NAME,
        workflow_id=frame.child_workflow_id,
        workflow_run_id="synthetic-child-run",
        namespace=frame.parent.namespace,
        workflow_namespace=frame.parent.namespace,
        activity_type=APPROVAL_BEGIN_ACTIVITY_NAME,
        activity_id="1",
        attempt=1,
        task_queue=TASK_CONTROL_TASK_QUEUE,
        start_to_close_timeout=timedelta(seconds=15),
        schedule_to_close_timeout=timedelta(seconds=60),
        heartbeat_timeout=timedelta(seconds=5),
        retry_policy=SimpleNamespace(maximum_attempts=5),
    )
    monkeypatch.setattr(activity, "in_activity", lambda: True)
    monkeypatch.setattr(activity, "info", lambda: info)
    monkeypatch.setattr(activity, "is_cancelled", lambda: False)
    monkeypatch.setattr(activity, "is_worker_shutdown", lambda: False)
    admission = TaskAgentApprovalRoundAdmission(
        request_checksum=agent_approval_round_checksum(frame),
        child_workflow_id=frame.child_workflow_id,
        workflow_build_id=frame.parent.workflow_build_id,
        run_generation=frame.parent.run_generation,
        deadline_at=frame.deadline_at,
        cancel_requested=False,
    )
    parent_description = SimpleNamespace(
        namespace=frame.parent.namespace,
        id=frame.parent.workflow_id,
        run_id=frame.parent.run_id,
        workflow_type=TASK_WORKFLOW_NAME,
        task_queue=TASK_WORKFLOW_TASK_QUEUE,
        status=WorkflowExecutionStatus.RUNNING,
        raw_description=DescribeWorkflowExecutionResponse(
            pending_children=[
                PendingChildExecutionInfo(
                    workflow_id=frame.child_workflow_id,
                    run_id=info.workflow_run_id,
                    workflow_type_name=APPROVAL_WORKFLOW_NAME,
                )
            ]
        ),
    )
    child_description = SimpleNamespace(
        namespace=frame.parent.namespace,
        id=frame.child_workflow_id,
        run_id=info.workflow_run_id,
        workflow_type=APPROVAL_WORKFLOW_NAME,
        task_queue=TASK_WORKFLOW_TASK_QUEUE,
        status=WorkflowExecutionStatus.RUNNING,
        raw_description=DescribeWorkflowExecutionResponse(
            workflow_execution_info=WorkflowExecutionInfo(
                parent_execution=WorkflowExecution(
                    workflow_id=frame.parent.workflow_id, run_id=frame.parent.run_id
                )
            ),
            pending_activities=[
                PendingActivityInfo(
                    activity_id="1",
                    activity_type=ActivityType(name=APPROVAL_BEGIN_ACTIVITY_NAME),
                    attempt=1,
                    maximum_attempts=5,
                    state=PendingActivityState.PENDING_ACTIVITY_STATE_STARTED,
                )
            ],
        ),
    )
    pending = child_description.raw_description.pending_activities[0]
    pending.scheduled_time.FromDatetime(datetime.now(UTC))
    pending.last_started_time.CopyFrom(pending.scheduled_time)
    parent = Mock(
        query=AsyncMock(return_value=admission), describe=AsyncMock(return_value=parent_description)
    )
    child = Mock(describe=AsyncMock(return_value=child_description))
    client = Mock(namespace=frame.parent.namespace)
    client.get_workflow_handle.side_effect = lambda identity, **_: (
        parent if identity == frame.parent.workflow_id else child
    )
    return (
        f,
        info,
        parent,
        parent_description,
        child_description,
        TemporalTaskAgentApprovalRoundVerifier(cast(Client, client)),
    )


async def test_exact_pending_child_is_admitted_only_as_its_original_parent_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, _, _, _, _, verifier = await native_host(monkeypatch)
    await verifier.verify(f.frame, "begin")


@pytest.mark.parametrize("operation", ["query", "describe"])
async def test_unavailable_current_parent_is_a_rejection_without_substituted_metadata(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    f, _, parent, _, _, verifier = await native_host(monkeypatch)
    getattr(parent, operation).side_effect = TimeoutError("synthetic-native-unavailable")
    with pytest.raises(ModelExecutionProofRejected, match="native_unavailable"):
        await verifier.verify(f.frame, "begin")


@pytest.mark.parametrize("status", list(RPCStatusCode))
async def test_only_bounded_transient_rpc_statuses_are_typed_as_observation_unavailability(
    monkeypatch: pytest.MonkeyPatch,
    status: RPCStatusCode,
) -> None:
    f, _, parent, _, _, verifier = await native_host(monkeypatch)
    parent.query.side_effect = RPCError("synthetic private RPC detail", status, b"synthetic")
    with pytest.raises(ModelExecutionProofRejected) as caught:
        await verifier.verify(f.frame, "begin")
    retryable = status in {
        RPCStatusCode.UNAVAILABLE,
        RPCStatusCode.DEADLINE_EXCEEDED,
        RPCStatusCode.RESOURCE_EXHAUSTED,
    }
    assert (type(caught.value) is NativeObservationUnavailable) is retryable
    assert str(caught.value) == "approval.round.native_unavailable"


@pytest.mark.parametrize(
    "error", [TimeoutError("synthetic"), ValueError("synthetic"), TypeError("synthetic")]
)
async def test_timeout_is_transient_but_malformed_native_frames_remain_permanent(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    f, _, parent, _, _, verifier = await native_host(monkeypatch)
    parent.query.side_effect = error
    with pytest.raises(ModelExecutionProofRejected) as caught:
        await verifier.verify(f.frame, "begin")
    assert (type(caught.value) is NativeObservationUnavailable) is isinstance(error, TimeoutError)


@pytest.mark.parametrize(
    "change",
    [
        "frame",
        "generation",
        "build",
        "cancel",
        "deadline",
        "parent_closed",
        "parent_run",
        "child_parent",
        "child_closed",
        "child_run",
        "pending_child",
        "pending_child_run",
        "pending_activity",
        "attempt",
        "paused",
        "local",
        "wrong_activity",
        "wrong_queue",
        "unbounded",
        "post_cancel",
        "timeout_before_deadline",
        "timeout_one_microsecond_early",
        "decision_after_deadline",
    ],
)
async def test_stale_or_unrelated_round_never_admits_a_human_decision(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f, info, parent, pd, cd, verifier = await native_host(monkeypatch)
    state = parent.query.return_value
    phase: ApprovalRoundPhase = "begin"
    if change in {"frame", "generation", "build", "cancel", "deadline"}:
        values = {
            "frame": {"request_checksum": "f" * 64},
            "generation": {"run_generation": 2},
            "build": {"workflow_build_id": "other"},
            "cancel": {"cancel_requested": True},
            "deadline": {"deadline_at": state.deadline_at + timedelta(seconds=1)},
        }
        parent.query.return_value = state.model_copy(update=values[change])
    elif change == "parent_closed":
        pd.status = WorkflowExecutionStatus.COMPLETED
    elif change == "parent_run":
        pd.run_id = "different-parent-run"
    elif change == "child_parent":
        cd.raw_description.workflow_execution_info.parent_execution.run_id = "different-parent-run"
    elif change == "child_closed":
        cd.status = WorkflowExecutionStatus.CANCELED
    elif change == "child_run":
        cd.run_id = "different-child-run"
    elif change == "pending_child":
        del pd.raw_description.pending_children[:]
    elif change == "pending_child_run":
        pd.raw_description.pending_children[0].run_id = "other-child"
    elif change == "pending_activity":
        del cd.raw_description.pending_activities[:]
    elif change == "attempt":
        cd.raw_description.pending_activities[0].attempt = 2
    elif change == "paused":
        cd.raw_description.pending_activities[0].paused = True
    elif change == "local":
        info.is_local = True
    elif change == "wrong_activity":
        info.activity_type = "gridcrew.task.agent.execute_step.v1"
    elif change == "wrong_queue":
        info.task_queue = "gridcrew.execution.tool.v1"
    elif change == "unbounded":
        info.heartbeat_timeout = None
    elif change == "post_cancel":
        flags = iter([False, True])
        monkeypatch.setattr(activity, "is_cancelled", lambda: next(flags))
    else:
        from gridcrew_temporal_workflows.agent_approval_execution import _ACTIVITIES

        phase = "timeout" if change.startswith("timeout_") else "decide"
        info.activity_type = _ACTIVITIES[phase]
        cd.raw_description.pending_activities[0].activity_type.name = info.activity_type
        if change == "timeout_one_microsecond_early":
            pending = cd.raw_description.pending_activities[0]
            pending.scheduled_time.FromDatetime(f.frame.deadline_at - timedelta(microseconds=1))
            pending.last_started_time.CopyFrom(pending.scheduled_time)
        if phase == "decide":
            cd.raw_description.pending_activities[0].last_started_time.FromDatetime(
                f.frame.deadline_at
            )
    with pytest.raises(ModelExecutionProofRejected):
        await verifier.verify(f.frame, phase)
