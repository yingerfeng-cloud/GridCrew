"""Real approval History verifier with explicit SDK transport/SQL/IAM/storage doubles."""

from datetime import UTC, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent_approval_execution import (
    TaskAgentApprovalExecutionAdmission,
    task_agent_approval_execution_checksum,
)
from gridcrew_persistence.approval_activities import _outcome_from_decision
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.approved_agent_execution import verify_approved_execution
from gridcrew_temporal_workflows.constants import APPROVAL_WORKFLOW_NAME, TASK_WORKFLOW_TASK_QUEUE
from gridcrew_temporal_workflows.task_agent import APPROVAL_EXECUTION_QUERY, EXECUTE_STEP
from temporalio.api.common.v1 import Payload
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import Client, WorkflowExecutionDescription, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition

from tests.fixtures.m3_approved_execution import approved_step


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "checksum",
        "cancel",
        "generation",
        "build",
        "deadline",
        "duplicate",
        "unbounded_count",
        "unbounded_bytes",
        "missing_child",
        "duplicate_child",
        "missing_result",
        "wrong_run",
        "missing_pause",
        "pause_time",
        "resume_time",
        "missing_step",
        "outcome",
        "child_parent",
        "child_status",
        "child_type",
        "child_queue",
        "unavailable",
    ],
)
async def test_approved_reference_requires_bounded_actual_parent_history_and_completed_child(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f, _, request, _ = await approved_step(monkeypatch)
    ref = request.approval
    assert ref is not None
    binding = f.frame.parent
    state = TaskAgentApprovalExecutionAdmission(
        reference_checksum=task_agent_approval_execution_checksum(ref),
        workflow_build_id=binding.workflow_build_id,
        run_generation=binding.run_generation,
        deadline=ref.deadline,
        cancel_requested=False,
    )
    events = [HistoryEvent(event_id=i) for i in range(1, 9)]
    events[0].workflow_task_started_event_attributes.SetInParent()
    events[0].event_time.FromDatetime(ref.paused_at)
    events[1].workflow_task_completed_event_attributes.started_event_id = 1
    init = events[2].start_child_workflow_execution_initiated_event_attributes
    init.workflow_id, init.workflow_task_completed_event_id = ref.child_workflow_id, 2
    done = events[3].child_workflow_execution_completed_event_attributes
    done.initiated_event_id = 3
    done.workflow_execution.workflow_id = ref.child_workflow_id
    done.workflow_execution.run_id = ref.child_run_id
    outcome = _outcome_from_decision(f.rounds[f.frame.approval_id, 1], f.decisions[0])
    done.result.payloads.extend(await DATA_CONVERTER.encode([outcome]))
    events[3].event_time.FromDatetime(ref.resumed_at)
    events[4].workflow_task_started_event_attributes.SetInParent()
    events[4].event_time.FromDatetime(ref.resumed_at)
    events[5].workflow_task_completed_event_attributes.started_event_id = 5
    scheduled = events[6].activity_task_scheduled_event_attributes
    scheduled.activity_type.name, scheduled.workflow_task_completed_event_id = EXECUTE_STEP, 6
    child = SimpleNamespace(
        namespace=binding.namespace,
        id=ref.child_workflow_id,
        run_id=ref.child_run_id,
        workflow_type=APPROVAL_WORKFLOW_NAME,
        task_queue=TASK_WORKFLOW_TASK_QUEUE,
        status=WorkflowExecutionStatus.COMPLETED,
        raw_description=SimpleNamespace(
            workflow_execution_info=SimpleNamespace(
                parent_execution=SimpleNamespace(
                    workflow_id=binding.workflow_id, run_id=binding.run_id
                )
            )
        ),
    )
    description = SimpleNamespace(id=binding.workflow_id, run_id=binding.run_id)
    if change in {"checksum", "cancel", "generation", "build", "deadline"}:
        field, value = {
            "checksum": ("reference_checksum", "f" * 64),
            "cancel": ("cancel_requested", True),
            "generation": ("run_generation", 2),
            "build": ("workflow_build_id", "another-build"),
            "deadline": ("deadline", state.deadline + timedelta(seconds=1)),
        }[change]
        state = state.model_copy(update={field: value})
    elif change == "duplicate":
        events.append(events[0])
    elif change == "unbounded_count":
        events.extend(HistoryEvent(event_id=i) for i in range(9, 4098))
    elif change == "unbounded_bytes":
        events[-1].workflow_execution_started_event_attributes.input.payloads.append(
            Payload(data=b"x" * (4 * 1024 * 1024))
        )
    elif change == "missing_child":
        events.remove(events[2])
    elif change == "duplicate_child":
        other = HistoryEvent(event_id=9)
        other.start_child_workflow_execution_initiated_event_attributes.CopyFrom(init)
        events.append(other)
    elif change == "missing_result":
        events.remove(events[3])
    elif change == "wrong_run":
        done.workflow_execution.run_id = "another-run"
    elif change == "missing_pause":
        init.workflow_task_completed_event_id = 99
    elif change == "pause_time":
        events[0].event_time.FromDatetime(ref.paused_at + timedelta(microseconds=1))
    elif change == "resume_time":
        events[4].event_time.FromDatetime(ref.resumed_at + timedelta(microseconds=1))
    elif change == "missing_step":
        scheduled.activity_type.name = "another-activity"
    elif change == "outcome":
        done.result.payloads.clear()
        done.result.payloads.extend(
            await DATA_CONVERTER.encode([outcome.model_copy(update={"decision": "rejected"})])
        )
    elif change == "child_parent":
        child.raw_description.workflow_execution_info.parent_execution.run_id = "another-parent"
    elif change == "child_status":
        child.status = WorkflowExecutionStatus.RUNNING
    elif change == "child_type":
        child.workflow_type = "another-workflow"
    elif change == "child_queue":
        child.task_queue = "another-queue"

    class Transport:
        data_converter = DATA_CONVERTER

        def get_workflow_handle(self, workflow_id: str, *, run_id: str) -> Any:
            assert (workflow_id, run_id) in {
                (binding.workflow_id, binding.run_id),
                (ref.child_workflow_id, ref.child_run_id),
            }
            return self

        async def query(self, name: str, **kwargs: Any) -> TaskAgentApprovalExecutionAdmission:
            assert name == APPROVAL_EXECUTION_QUERY
            assert kwargs["reject_condition"] == QueryRejectCondition.NOT_OPEN
            if change == "unavailable":
                raise RuntimeError("Synthetic native service unavailable")
            return state

        async def fetch_history_events(self, **kwargs: Any):  # type: ignore[no-untyped-def]
            assert kwargs["page_size"] == 100
            for event in events:
                yield event

        async def describe(self, **_: Any) -> Any:
            return child

    call = verify_approved_execution(
        cast(Client, Transport()), binding, request, cast(WorkflowExecutionDescription, description)
    )
    if change == "none":
        await call
        assert events[0].event_time.ToDatetime(tzinfo=UTC) == ref.paused_at
    else:
        with pytest.raises(ModelExecutionProofRejected, match=r"approval_execution\.native_proof"):
            await call
