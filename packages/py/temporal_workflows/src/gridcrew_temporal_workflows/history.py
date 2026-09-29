"""Pure verification of native Continue-As-New histories, not an execution engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from gridcrew_contracts import TaskWorkflowInput
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowHistory

from gridcrew_temporal_workflows.constants import TASK_WORKFLOW_NAME, TASK_WORKFLOW_TASK_QUEUE
from gridcrew_temporal_workflows.converter import DATA_CONVERTER


class ContinuationObservationPending(RuntimeError):
    """The new Run exists but no actual Worker build has been observed yet."""


@dataclass(frozen=True, slots=True)
class VerifiedContinuation:
    parent_run_id: str
    run_id: str
    first_run_id: str
    run_generation: int
    parent_closed_at: datetime
    parent_close_event_id: int
    started_at: datetime
    worker_build_id: str
    request: TaskWorkflowInput


@dataclass(frozen=True, slots=True)
class VerifiedWorkerBuild:
    event_id: int
    build_id: str
    observed_at: datetime


async def verify_worker_build_history(
    history: WorkflowHistory,
    *,
    workflow_id: str,
    run_id: str,
    tenant_id: UUID,
    task_id: UUID,
) -> tuple[VerifiedWorkerBuild, ...]:
    """Actual native stamps only: no release build, configured build or identity fallback."""
    if (
        history.workflow_id != workflow_id
        or not history.events
        or history.events[0].event_type != EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_STARTED")
        or history.run_id != run_id
    ):
        raise ValueError("Worker build history has another execution identity")
    started = history.events[0].workflow_execution_started_event_attributes
    arguments = await DATA_CONVERTER.decode(started.input.payloads, [TaskWorkflowInput])
    if (
        (started.workflow_id and started.workflow_id != workflow_id)
        or started.workflow_type.name != TASK_WORKFLOW_NAME
        or started.task_queue.name != TASK_WORKFLOW_TASK_QUEUE
        or len(arguments) != 1
        or not isinstance(arguments[0], TaskWorkflowInput)
        or arguments[0].tenant_id != tenant_id
        or arguments[0].task_id != task_id
    ):
        raise ValueError("Worker build history does not belong to the scoped Task")
    observations = []
    for event in history.events:
        if event.event_type != EventType.Value("EVENT_TYPE_WORKFLOW_TASK_COMPLETED"):
            continue
        build = event.workflow_task_completed_event_attributes.worker_version.build_id
        if not build:
            # Older Workers without SDK build_id have genuinely unobserved build metadata.
            continue
        if len(build) > 256:
            raise ValueError("Native Worker build exceeds the bounded metadata contract")
        observations.append(
            VerifiedWorkerBuild(event.event_id, build, event.event_time.ToDatetime(tzinfo=UTC))
        )
    return tuple(observations)


async def verify_continuation_histories(
    parent: WorkflowHistory,
    current: WorkflowHistory,
    *,
    workflow_id: str,
    parent_run_id: str,
    run_id: str,
    tenant_id: UUID,
    task_id: UUID,
) -> VerifiedContinuation:
    """Caller fetches exact Runs; verify both native links and identical carried input."""
    if (
        parent.workflow_id != workflow_id
        or current.workflow_id != workflow_id
        or not parent.events
        or not current.events
        or run_id == parent_run_id
        or parent.events[-1].event_type
        != EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_CONTINUED_AS_NEW")
        or parent.events[0].event_type != EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_STARTED")
        or current.events[0].event_type != EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_STARTED")
    ):
        raise ValueError("Histories do not describe a native continuation")
    previous_start = parent.events[0].workflow_execution_started_event_attributes
    closed = parent.events[-1].workflow_execution_continued_as_new_event_attributes
    started = current.events[0].workflow_execution_started_event_attributes
    if (
        closed.new_execution_run_id != run_id
        or started.continued_execution_run_id != parent_run_id
        or started.first_execution_run_id != previous_start.first_execution_run_id
        or started.workflow_id != workflow_id
        or closed.workflow_type.name != TASK_WORKFLOW_NAME
        or started.workflow_type.name != TASK_WORKFLOW_NAME
        or previous_start.workflow_type.name != TASK_WORKFLOW_NAME
        or closed.task_queue.name != TASK_WORKFLOW_TASK_QUEUE
        or started.task_queue.name != TASK_WORKFLOW_TASK_QUEUE
        or previous_start.task_queue.name != TASK_WORKFLOW_TASK_QUEUE
        or closed.input != started.input
        or previous_start.memo != started.memo
    ):
        raise ValueError("Continue-As-New execution identity changed")
    previous_args = await DATA_CONVERTER.decode(previous_start.input.payloads, [TaskWorkflowInput])
    current_args = await DATA_CONVERTER.decode(started.input.payloads, [TaskWorkflowInput])
    if len(previous_args) != 1 or len(current_args) != 1:
        raise ValueError("Continuation has invalid argument count")
    previous = previous_args[0]
    request = current_args[0]
    if not isinstance(previous, TaskWorkflowInput) or not isinstance(request, TaskWorkflowInput):
        raise ValueError("Continuation has invalid Task input")
    continuation = request.continuation
    generation = previous.continuation.run_generation if previous.continuation else 1
    if (
        continuation is None
        or continuation.parent_run_id != parent_run_id
        or continuation.run_generation != generation + 1
        or request.tenant_id != tenant_id
        or request.task_id != task_id
        or previous.tenant_id != tenant_id
        or previous.task_id != task_id
        or request.correlation_id != previous.correlation_id
        or request.trace_id != previous.trace_id
        or request.projection_sequence is not None
    ):
        raise ValueError("Continuation does not preserve its original Task and generation")
    builds = [
        event.workflow_task_completed_event_attributes.worker_version.build_id
        for event in current.events
        if event.event_type == EventType.Value("EVENT_TYPE_WORKFLOW_TASK_COMPLETED")
    ]
    build = next((item for item in builds if item), "")
    if not build:
        raise ContinuationObservationPending("Continued Run has not completed a Workflow Task yet")
    if len(build) > 256:
        raise ValueError("Continued Run has no observable Worker build")
    return VerifiedContinuation(
        parent_run_id=parent_run_id,
        run_id=run_id,
        first_run_id=started.first_execution_run_id,
        run_generation=continuation.run_generation,
        parent_closed_at=parent.events[-1].event_time.ToDatetime(tzinfo=UTC),
        parent_close_event_id=parent.events[-1].event_id,
        started_at=current.events[0].event_time.ToDatetime(tzinfo=UTC),
        worker_build_id=build,
        request=request,
    )
