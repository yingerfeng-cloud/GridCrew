"""Owned verifier delivery abandonment, without deleting Artifact or Evidence history."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Self, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from gridcrew_application import ResourceConflict, ResourceNotFound
from gridcrew_contracts import CompensateTaskResult, TaskWorkflowInput
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.dispatch import _append_execution_event
from gridcrew_persistence.models import (
    ActivityOperation,
    Artifact,
    ArtifactVersion,
    AuditEvent,
    CompensationReceipt,
    DigitalEmployee,
    EmployeeRelease,
    OutboxEvent,
    Task,
    TaskDeliverable,
    TaskInputArtifact,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_activities import (
    _digest,
    _verified_operation_result,
    inspection_operation_id,
    inspection_request_hash,
    lock_inspection_operation,
)

_ACTION = "abandon_verification_delivery"

if TYPE_CHECKING:
    from gridcrew_persistence.task_agent_controls import SqlTaskAgentControlStore


class SqlTaskCompensationStore:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        agent_controls: SqlTaskAgentControlStore | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._agent_controls = agent_controls

    @classmethod
    def from_engine(
        cls, engine: AsyncEngine, *, agent_controls: SqlTaskAgentControlStore | None = None
    ) -> Self:
        return cls(
            async_sessionmaker(engine, expire_on_commit=False), agent_controls=agent_controls
        )

    async def _is_agent_task(self, request: TaskWorkflowInput) -> bool:
        if self._agent_controls is None:
            return False
        # Cancellation may arrive before prepare returns its M3 bootstrap. Choose
        # cleanup from the immutable Release fact, never a caller mode flag.
        async with self._session_factory() as session:
            task = await session.scalar(
                select(Task).where(Task.tenant_id == request.tenant_id, Task.id == request.task_id)
            )
            if task is None:
                raise ResourceNotFound("compensation task not found")
            release = await session.scalar(
                select(EmployeeRelease).where(
                    EmployeeRelease.tenant_id == request.tenant_id,
                    EmployeeRelease.id == task.employee_release_id,
                )
            )
            if release is None:
                raise ResourceNotFound("compensation release not found")
            return release.source_kind == "assembly"

    async def compensate_inspection(
        self,
        request: TaskWorkflowInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
        native_activity_id: str | None = None,
    ) -> CompensateTaskResult:
        if await self._is_agent_task(request):
            assert self._agent_controls is not None
            return await self._agent_controls.compensate_result(
                request,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                native_activity_id=native_activity_id,
            )
        operation_id = inspection_operation_id(request)
        compensation_id = uuid5(NAMESPACE_URL, f"gridcrew/m2/{operation_id}/{_ACTION}/v1")
        request_hash = inspection_request_hash(request, workflow_id)
        compensation_hash = _digest(
            {
                "tenant_id": str(request.tenant_id),
                "task_id": str(request.task_id),
                "original_operation_id": str(operation_id),
                "action": _ACTION,
            }
        )
        async with self._session_factory() as session, session.begin():
            await lock_inspection_operation(session, operation_id)
            task = await session.scalar(
                select(Task).where(Task.tenant_id == request.tenant_id, Task.id == request.task_id)
            )
            if task is None:
                raise ResourceNotFound("compensation task not found")
            chain = await session.scalar(
                select(WorkflowExecutionChain).where(
                    WorkflowExecutionChain.tenant_id == request.tenant_id,
                    WorkflowExecutionChain.task_id == request.task_id,
                    WorkflowExecutionChain.namespace == namespace,
                    WorkflowExecutionChain.workflow_id == workflow_id,
                    WorkflowExecutionChain.current_run_id == run_id,
                )
            )
            run = await session.scalar(
                select(WorkflowExecutionRun).where(
                    WorkflowExecutionRun.tenant_id == request.tenant_id,
                    WorkflowExecutionRun.task_id == request.task_id,
                    WorkflowExecutionRun.run_id == run_id,
                )
            )
            if chain is None or run is None:
                raise ResourceConflict("compensation does not belong to the current Task Run")
            operation = await session.scalar(
                select(ActivityOperation)
                .where(
                    ActivityOperation.tenant_id == request.tenant_id,
                    ActivityOperation.operation_id == operation_id,
                )
                .with_for_update()
            )
            if operation is not None and (
                operation.task_id != request.task_id
                or operation.operation_type != "inspect_artifact"
                or operation.request_hash != request_hash
            ):
                raise ResourceConflict("compensation operation subject changed")
            result = _compensation_result(request, operation, compensation_id)
            receipt = await session.scalar(
                select(CompensationReceipt).where(
                    CompensationReceipt.tenant_id == request.tenant_id,
                    CompensationReceipt.compensation_operation_id == compensation_id,
                )
            )
            result_digest = _digest(cast(dict[str, object], result.model_dump(mode="json")))
            if receipt is not None:
                if (
                    receipt.request_hash != compensation_hash
                    or receipt.original_operation_id != operation_id
                    or receipt.result != "completed"
                    or receipt.result_digest != result_digest
                    or operation is None
                    or operation.state != "compensated"
                ):
                    raise ResourceConflict("compensation receipt cannot be verified")
                return result
            if run.close_status is not None:
                raise ResourceConflict("a closed Task Run cannot begin compensation")
            if operation is not None and operation.state not in {
                "claimed",
                "applied",
                "compensation_pending",
            }:
                raise ResourceConflict("unknown operation outcome requires verification")
            # Revocation prevents new delivery, but cannot prevent cleanup of our own
            # reversible result. Resolve the fixed employee identity without enabling it.
            employee = await session.scalar(
                select(DigitalEmployee)
                .join(
                    EmployeeRelease,
                    (EmployeeRelease.tenant_id == DigitalEmployee.tenant_id)
                    & (EmployeeRelease.digital_employee_id == DigitalEmployee.id),
                )
                .where(
                    EmployeeRelease.tenant_id == request.tenant_id,
                    EmployeeRelease.id == task.employee_release_id,
                )
            )
            if employee is None:
                raise ResourceNotFound("compensation employee identity not found")
            now = datetime.now(UTC)
            if operation is None:
                primary = await session.scalar(
                    select(TaskInputArtifact).where(
                        TaskInputArtifact.tenant_id == request.tenant_id,
                        TaskInputArtifact.task_id == request.task_id,
                        TaskInputArtifact.input_role == "primary",
                    )
                )
                if primary is None:
                    raise ResourceNotFound("compensation input reference not found")
                operation = ActivityOperation(
                    tenant_id=request.tenant_id,
                    operation_id=operation_id,
                    task_id=request.task_id,
                    operation_type="inspect_artifact",
                    target_type="artifact_version",
                    target_id=primary.artifact_id,
                    request_hash=request_hash,
                    state="compensated",
                    first_run_id=run_id,
                    attempt_count=0,
                    outcome_verified_at=now,
                )
                session.add(operation)
                await session.flush()
            if result.outcome == "abandoned":
                delivered = _verified_operation_result(operation, request)
                artifact = await session.scalar(
                    select(Artifact)
                    .where(
                        Artifact.tenant_id == request.tenant_id,
                        Artifact.id == delivered.output_artifact_id,
                    )
                    .with_for_update()
                )
                version = await session.scalar(
                    select(ArtifactVersion).where(
                        ArtifactVersion.tenant_id == request.tenant_id,
                        ArtifactVersion.artifact_id == delivered.output_artifact_id,
                        ArtifactVersion.version == delivered.output_artifact_version,
                        ArtifactVersion.checksum == delivered.output_checksum,
                    )
                )
                deliverable = await session.scalar(
                    select(TaskDeliverable).where(
                        TaskDeliverable.tenant_id == request.tenant_id,
                        TaskDeliverable.task_id == request.task_id,
                        TaskDeliverable.artifact_id == delivered.output_artifact_id,
                        TaskDeliverable.artifact_version == delivered.output_artifact_version,
                    )
                )
                if artifact is None or version is None or deliverable is None:
                    raise ResourceConflict("delivery facts do not match the verified receipt")
                artifact.status = "disabled"
                artifact.version += 1
                artifact.updated_by = employee.principal_id
            operation.state = "compensated"
            operation.outcome_verified_at = now
            session.add(
                CompensationReceipt(
                    tenant_id=request.tenant_id,
                    compensation_operation_id=compensation_id,
                    original_operation_id=operation_id,
                    task_id=request.task_id,
                    action=_ACTION,
                    request_hash=compensation_hash,
                    result="completed",
                    result_digest=result_digest,
                    performed_by=employee.principal_id,
                    performed_at=now,
                )
            )
            summary = cast(dict[str, object], result.model_dump(mode="json"))
            session.add_all(
                [
                    AuditEvent(
                        id=uuid4(),
                        tenant_id=task.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                        actor_id=employee.principal_id,
                        actor_type="digital_employee",
                        action="task:compensate_result",
                        object_type="task",
                        object_id=task.id,
                        before_summary=None,
                        after_summary=summary,
                        reason="Temporal-directed reversible delivery abandonment",
                        result="success",
                        policy_versions=["m2:file-verifier-compensation-v1"],
                        schema_version=1,
                        correlation_id=request.correlation_id,
                        trace_id=request.trace_id,
                        occurred_at=now,
                    ),
                    OutboxEvent(
                        event_id=uuid4(),
                        event_type="gridcrew.task.result_abandoned.v1",
                        schema_version=1,
                        tenant_id=task.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                        actor_id=employee.principal_id,
                        actor_type="digital_employee",
                        occurred_at=now,
                        producer="gridcrew-worker-tool",
                        correlation_id=request.correlation_id,
                        causation_id=None,
                        trace_id=request.trace_id,
                        idempotency_key=f"task-compensation:{compensation_id}",
                        aggregate_type="task",
                        aggregate_id=task.id,
                        aggregate_version=task.version,
                        payload={"aggregate_id": str(task.id), "result": summary},
                        status="pending",
                        attempt_count=0,
                        available_at=now,
                    ),
                ]
            )
            await _append_execution_event(
                session,
                tenant_id=request.tenant_id,
                task_id=request.task_id,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                state="compensated",
                progress=95,
                source="workflow_activity",
                source_event_id=f"activity:compensate:{compensation_id}",
                observed_at=now,
                actor_id=employee.principal_id,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
                detail_code=result.outcome,
                run_sequence=request.projection_sequence,
            )
            await session.flush()
            return result

    async def mark_pending(
        self,
        request: TaskWorkflowInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
        native_activity_id: str | None = None,
    ) -> None:
        if await self._is_agent_task(request):
            assert self._agent_controls is not None
            await self._agent_controls.mark_pending(
                request,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                native_activity_id=native_activity_id,
            )
            return
        operation_id = inspection_operation_id(request)
        async with self._session_factory() as session, session.begin():
            await lock_inspection_operation(session, operation_id)
            chain = await session.scalar(
                select(WorkflowExecutionChain).where(
                    WorkflowExecutionChain.tenant_id == request.tenant_id,
                    WorkflowExecutionChain.task_id == request.task_id,
                    WorkflowExecutionChain.namespace == namespace,
                    WorkflowExecutionChain.workflow_id == workflow_id,
                    WorkflowExecutionChain.current_run_id == run_id,
                )
            )
            task = await session.scalar(
                select(Task).where(Task.tenant_id == request.tenant_id, Task.id == request.task_id)
            )
            run = await session.scalar(
                select(WorkflowExecutionRun).where(
                    WorkflowExecutionRun.tenant_id == request.tenant_id,
                    WorkflowExecutionRun.task_id == request.task_id,
                    WorkflowExecutionRun.run_id == run_id,
                    WorkflowExecutionRun.close_status.is_(None),
                )
            )
            if chain is None or task is None or run is None:
                raise ResourceConflict("pending compensation belongs to another or closed Run")
            operation = await session.scalar(
                select(ActivityOperation).where(
                    ActivityOperation.tenant_id == request.tenant_id,
                    ActivityOperation.operation_id == operation_id,
                )
            )
            if operation is not None and operation.state in {"claimed", "applied"}:
                receipt_present = operation.external_receipt is not None
                operation.state = (
                    "compensation_pending"
                    if (operation.state == "applied") == receipt_present
                    else "outcome_unknown"
                )
            await _append_execution_event(
                session,
                tenant_id=request.tenant_id,
                task_id=request.task_id,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                state="compensation_pending",
                progress=90,
                source="workflow_activity",
                source_event_id=(
                    f"activity:compensation-pending:{operation_id}:{run_id}"
                    + (f":{request.projection_sequence}" if request.projection_sequence else "")
                ),
                observed_at=datetime.now(UTC),
                actor_id=task.requester_principal_id,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
                detail_code="compensation_activity_failed",
                run_sequence=request.projection_sequence,
            )
            await session.flush()


def _compensation_result(
    request: TaskWorkflowInput,
    operation: ActivityOperation | None,
    compensation_id: UUID,
) -> CompensateTaskResult:
    delivered = None
    if operation is not None and operation.state == "claimed" and operation.external_receipt:
        raise ResourceConflict("unapplied operation has an unexpected delivery receipt")
    if operation is not None and operation.external_receipt is not None:
        delivered = _verified_operation_result(operation, request)
    elif operation is not None and operation.state == "applied":
        raise ResourceConflict("applied delivery has no verifiable receipt")
    return CompensateTaskResult.model_validate(
        {
            "task_id": request.task_id,
            "original_operation_id": inspection_operation_id(request),
            "compensation_operation_id": compensation_id,
            "outcome": "abandoned" if delivered else "no_delivery",
            "output_artifact_id": delivered.output_artifact_id if delivered else None,
            "evidence_id": delivered.evidence_id if delivered else None,
        }
    )
