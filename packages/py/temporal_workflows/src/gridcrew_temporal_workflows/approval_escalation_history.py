"""Prove the original timeout and human-wait boundary from the actual parent History."""

from datetime import UTC, datetime, timedelta

from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalReference
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from gridcrew_contracts.task_agent_escalation import TaskAgentEscalationRequest
from gridcrew_contracts.task_agent_escalation_origin import TaskAgentEscalationOrigin
from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome
from gridcrew_domain.assembly import payload_checksum
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import Client, WorkflowExecutionStatus

from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import ESCALATE_APPROVAL


def _reject() -> ModelExecutionProofRejected:
    return ModelExecutionProofRejected("approval.escalation.history")


def _started(events: dict[int, HistoryEvent], completed_id: int, build: str) -> datetime:
    completed = events[completed_id]
    if not completed.HasField("workflow_task_completed_event_attributes"):
        raise _reject()
    a = completed.workflow_task_completed_event_attributes
    started = events[a.started_event_id]
    if (
        a.worker_version.build_id != build
        or not started.HasField("workflow_task_started_event_attributes")
        or not started.HasField("event_time")
    ):
        raise _reject()
    return started.event_time.ToDatetime(tzinfo=UTC)


async def verify_escalation_history(
    client: Client,
    binding: ModelExecutionBinding,
    events: dict[int, HistoryEvent],
    origin: TaskAgentEscalationOrigin,
    *,
    selected_event: HistoryEvent | None = None,
    current_child_initiated_id: int | None = None,
    current_preparation_checksum: str | None = None,
    deadline_at: datetime | None = None,
) -> datetime:
    initiated = [
        e
        for e in events.values()
        if e.HasField("start_child_workflow_execution_initiated_event_attributes")
        and e.start_child_workflow_execution_initiated_event_attributes.workflow_id
        == origin.source_child_workflow_id
    ]
    if len(initiated) != 1:
        raise _reject()
    init = initiated[0]
    a = init.start_child_workflow_execution_initiated_event_attributes
    if (a.workflow_type.name, a.task_queue.name) != (
        APPROVAL_WORKFLOW_NAME,
        TASK_WORKFLOW_TASK_QUEUE,
    ):
        raise _reject()
    frames = await client.data_converter.decode(a.input.payloads, [TaskAgentApprovalWorkflowInput])
    if len(frames) != 1:
        raise _reject()
    frame = TaskAgentApprovalWorkflowInput.model_validate(frames[0])
    if (
        frame.parent,
        frame.round,
        frame.preparation.operation_id,
        frame.preparation.document_checksum,
        frame.subject_digest,
        frame.deadline_at,
        frame.preparation.escalation_origin,
    ) != (
        binding,
        1,
        origin.source_operation_id,
        origin.source_document_checksum,
        origin.source_subject_digest,
        origin.source_deadline_at,
        None,
    ):
        raise _reject()
    paused = _started(events, a.workflow_task_completed_event_id, binding.workflow_build_id)
    if paused != origin.paused_at:
        raise _reject()
    completed = [
        e
        for e in events.values()
        if e.HasField("child_workflow_execution_completed_event_attributes")
        and e.child_workflow_execution_completed_event_attributes.initiated_event_id
        == init.event_id
    ]
    if len(completed) != 1 or completed[0].event_id <= init.event_id:
        raise _reject()
    done = completed[0]
    result = done.child_workflow_execution_completed_event_attributes
    if (result.workflow_execution.workflow_id, result.workflow_execution.run_id) != (
        frame.child_workflow_id,
        origin.source_child_run_id,
    ):
        raise _reject()
    outcomes = await client.data_converter.decode(result.result.payloads, [ApprovalWorkflowOutcome])
    if len(outcomes) != 1:
        raise _reject()
    outcome = ApprovalWorkflowOutcome.model_validate(outcomes[0])
    if (
        outcome.approval_id,
        outcome.round,
        outcome.subject_digest,
        outcome.decision,
        outcome.command_id,
        outcome.decided_by,
        outcome.decided_at,
        outcome.conditions,
    ) != (
        frame.approval_id,
        1,
        frame.subject_digest,
        "timed_out",
        origin.timeout_command_id,
        origin.timeout_actor_id,
        origin.timed_out_at,
        None,
    ) or (
        payload_checksum(outcome.model_dump(mode="json")) != origin.timeout_outcome_checksum
        or not done.HasField("event_time")
        or done.event_time.ToDatetime(tzinfo=UTC) > origin.selected_at
    ):
        raise _reject()
    if selected_event is None:
        if current_child_initiated_id is None:
            raise _reject()
        scheduled = [
            e
            for e in events.values()
            if done.event_id < e.event_id < current_child_initiated_id
            and e.HasField("activity_task_scheduled_event_attributes")
            and e.activity_task_scheduled_event_attributes.activity_type.name == ESCALATE_APPROVAL
        ]
        if len(scheduled) != 1:
            raise _reject()
        selected = scheduled[0]
        applied = [
            e
            for e in events.values()
            if e.HasField("activity_task_completed_event_attributes")
            and e.activity_task_completed_event_attributes.scheduled_event_id == selected.event_id
            and selected.event_id < e.event_id < current_child_initiated_id
        ]
        if len(applied) != 1:
            raise _reject()
        refs = await client.data_converter.decode(
            applied[0].activity_task_completed_event_attributes.result.payloads,
            [TaskAgentApprovalReference],
        )
        if len(refs) != 1:
            raise _reject()
        ref = TaskAgentApprovalReference.model_validate(refs[0])
        if (
            ref.round,
            ref.approval_id,
            ref.escalation_origin,
            ref.document_checksum,
            ref.deadline_at,
        ) != (2, frame.approval_id, origin, current_preparation_checksum, deadline_at):
            raise _reject()
    else:
        selected = selected_event
    if selected.event_id <= done.event_id:
        raise _reject()
    scheduled_attr = selected.activity_task_scheduled_event_attributes
    if (scheduled_attr.activity_type.name, scheduled_attr.task_queue.name) != (
        ESCALATE_APPROVAL,
        TASK_CONTROL_TASK_QUEUE,
    ):
        raise _reject()
    if (
        _started(events, scheduled_attr.workflow_task_completed_event_id, binding.workflow_build_id)
        != origin.selected_at
    ):
        raise _reject()
    requests = await client.data_converter.decode(
        scheduled_attr.input.payloads, [TaskAgentEscalationRequest]
    )
    if len(requests) != 1:
        raise _reject()
    request = TaskAgentEscalationRequest.model_validate(requests[0])
    if (
        request.source != frame
        or request.outcome != outcome
        or request.origin() != origin
        or (deadline_at is not None and request.deadline_at != deadline_at)
    ):
        raise _reject()
    child = await client.get_workflow_handle(
        origin.source_child_workflow_id, run_id=origin.source_child_run_id
    ).describe(rpc_timeout=timedelta(seconds=2))
    if (
        child.namespace,
        child.id,
        child.run_id,
        child.workflow_type,
        child.task_queue,
        child.status,
    ) != (
        binding.namespace,
        frame.child_workflow_id,
        origin.source_child_run_id,
        APPROVAL_WORKFLOW_NAME,
        TASK_WORKFLOW_TASK_QUEUE,
        WorkflowExecutionStatus.COMPLETED,
    ) or (
        child.raw_description.workflow_execution_info.parent_execution.workflow_id,
        child.raw_description.workflow_execution_info.parent_execution.run_id,
    ) != (binding.workflow_id, binding.run_id):
        raise _reject()
    return paused
