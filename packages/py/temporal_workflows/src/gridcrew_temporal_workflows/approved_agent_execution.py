"""Bind approval credit to actual parent History and completed child results."""

import asyncio
from datetime import UTC, timedelta

from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentDeliveryRequest, TaskAgentStepRequest
from gridcrew_contracts.task_agent_approval_execution import (
    TaskAgentApprovalExecutionAdmission,
    task_agent_approval_execution_checksum,
)
from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome
from gridcrew_domain.assembly import payload_checksum
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import Client, WorkflowExecutionDescription, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition

from gridcrew_temporal_workflows.approval_escalation_history import verify_escalation_history
from gridcrew_temporal_workflows.constants import APPROVAL_WORKFLOW_NAME, TASK_WORKFLOW_TASK_QUEUE
from gridcrew_temporal_workflows.task_agent import APPROVAL_EXECUTION_QUERY, EXECUTE_STEP


def _reject(code: str = "rejected") -> ModelExecutionProofRejected:
    return ModelExecutionProofRejected("task.approval_execution.native_proof." + code)


async def verify_approved_execution(
    client: Client,
    binding: ModelExecutionBinding,
    request: TaskAgentStepRequest | TaskAgentDeliveryRequest,
    description: WorkflowExecutionDescription,
) -> None:
    ref = request.approval
    if ref is None:
        return
    stage = "admission"
    try:
        async with asyncio.timeout(5):
            parent = client.get_workflow_handle(binding.workflow_id, run_id=binding.run_id)
            state = TaskAgentApprovalExecutionAdmission.model_validate(
                await parent.query(
                    APPROVAL_EXECUTION_QUERY,
                    result_type=TaskAgentApprovalExecutionAdmission,
                    reject_condition=QueryRejectCondition.NOT_OPEN,
                    rpc_timeout=timedelta(seconds=2),
                )
            )
            if (
                state.reference_checksum != task_agent_approval_execution_checksum(ref)
                or state.workflow_build_id != binding.workflow_build_id
                or state.run_generation != binding.run_generation
                or state.deadline != ref.deadline
                or state.cancel_requested
                or ref.original_deadline != request.decision.inputs.deadline
            ):
                raise _reject()
            stage = "history"
            events: dict[int, HistoryEvent] = {}
            size = 0
            async for event in parent.fetch_history_events(
                page_size=100, rpc_timeout=timedelta(seconds=2)
            ):
                size += event.ByteSize()
                if len(events) >= 4096 or size > 4 * 1024 * 1024 or event.event_id in events:
                    raise _reject()
                events[event.event_id] = event
            initiated = [
                e
                for e in events.values()
                if e.HasField("start_child_workflow_execution_initiated_event_attributes")
                and e.start_child_workflow_execution_initiated_event_attributes.workflow_id
                == ref.child_workflow_id
            ]
            if len(initiated) != 1:
                raise _reject()
            init = initiated[0]
            completed = [
                e
                for e in events.values()
                if e.HasField("child_workflow_execution_completed_event_attributes")
                and e.child_workflow_execution_completed_event_attributes.initiated_event_id
                == init.event_id
            ]
            if len(completed) != 1:
                raise _reject()
            done = completed[0]
            result = done.child_workflow_execution_completed_event_attributes
            if (result.workflow_execution.workflow_id, result.workflow_execution.run_id) != (
                ref.child_workflow_id,
                ref.child_run_id,
            ):
                raise _reject()
            stage = "pause"
            pause_task = events[
                init.start_child_workflow_execution_initiated_event_attributes.workflow_task_completed_event_id
            ]
            if ref.escalation_origin is not None:
                paused_at = await verify_escalation_history(
                    client,
                    binding,
                    events,
                    ref.escalation_origin,
                    current_child_initiated_id=init.event_id,
                    current_preparation_checksum=ref.preparation_checksum,
                    deadline_at=ref.approval_deadline,
                )
            else:
                paused = events[
                    pause_task.workflow_task_completed_event_attributes.started_event_id
                ]
                paused_at = paused.event_time.ToDatetime(tzinfo=UTC)
            if paused_at != ref.paused_at:
                raise _reject()
            scheduled = [
                e
                for e in events.values()
                if e.event_id > done.event_id
                and e.HasField("activity_task_scheduled_event_attributes")
                and e.activity_task_scheduled_event_attributes.activity_type.name == EXECUTE_STEP
            ]
            if not scheduled:
                raise _reject()
            first = min(scheduled, key=lambda e: e.event_id)
            stage = "resume"
            resume_task = events[
                first.activity_task_scheduled_event_attributes.workflow_task_completed_event_id
            ]
            resumed = events[resume_task.workflow_task_completed_event_attributes.started_event_id]
            if (
                resumed.event_time.ToDatetime(tzinfo=UTC) != ref.resumed_at
                or done.event_time.ToDatetime(tzinfo=UTC) > ref.resumed_at
            ):
                raise _reject()
            stage = "outcome"
            outcomes = await client.data_converter.decode(
                result.result.payloads, [ApprovalWorkflowOutcome]
            )
            if len(outcomes) != 1:
                raise _reject()
            outcome = ApprovalWorkflowOutcome.model_validate(outcomes[0])
            if (outcome.approval_id, outcome.round, outcome.subject_digest) != (
                ref.approval_id,
                ref.round,
                ref.subject_digest,
            ) or (
                outcome.decision not in {"approved", "conditionally_approved"}
                or payload_checksum(outcome.model_dump(mode="json")) != ref.outcome_checksum
            ):
                raise _reject()
            stage = "child"
            child = await client.get_workflow_handle(
                ref.child_workflow_id, run_id=ref.child_run_id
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
                ref.child_workflow_id,
                ref.child_run_id,
                APPROVAL_WORKFLOW_NAME,
                TASK_WORKFLOW_TASK_QUEUE,
                WorkflowExecutionStatus.COMPLETED,
            ) or (
                child.raw_description.workflow_execution_info.parent_execution.workflow_id,
                child.raw_description.workflow_execution_info.parent_execution.run_id,
            ) != (binding.workflow_id, binding.run_id):
                raise _reject()
            if (description.id, description.run_id) != (binding.workflow_id, binding.run_id):
                raise _reject()
    except ModelExecutionProofRejected:
        raise
    except Exception as error:
        raise _reject(f"{stage}.{type(error).__name__}") from None
