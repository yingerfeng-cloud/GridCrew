"""Trusted Task Activity facts and idempotent Artifact/Evidence commit."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from gridcrew_application import InvalidMutation, ResourceConflict, ResourceNotFound
from gridcrew_application.execution import (
    BUILTIN_TASK_INPUT_SCHEMA,
    BUILTIN_TASK_OUTPUT_SCHEMA,
)
from gridcrew_contracts import (
    InspectTaskArtifactResult,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskWorkflowInput,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.dispatch import _append_execution_event
from gridcrew_persistence.models import (
    ActivityOperation,
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    AuditEvent,
    DigitalEmployee,
    EmployeeRelease,
    Evidence,
    OutboxEvent,
    Task,
    TaskDeliverable,
    TaskInputArtifact,
    WorkflowExecutionChain,
)

_ACTIVITY_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/m2/task-activity/v1")


@dataclass(frozen=True, slots=True)
class TaskInspectionSource:
    operation_id: UUID
    request_hash: str
    tenant_id: UUID
    task_id: UUID
    organization_id: UUID
    workspace_id: UUID
    requester_principal_id: UUID
    employee_principal_id: UUID
    source_artifact_id: UUID
    source_artifact_version: int
    object_key: str
    checksum: str
    size_bytes: int
    media_type: str
    existing_result: InspectTaskArtifactResult | None


class SqlTaskActivityStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlTaskActivityStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def prepare_task(
        self,
        request: TaskWorkflowInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
    ) -> PrepareTaskActivityResult:
        async with self._session_factory() as session, session.begin():
            task, release, _, inputs = await _validated_task(
                session, request, workflow_id=workflow_id, run_id=run_id
            )
            await _append_execution_event(
                session,
                tenant_id=request.tenant_id,
                task_id=request.task_id,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                state="validated",
                progress=15,
                source="workflow_activity",
                source_event_id=f"activity:prepare:{run_id}:{request.task_id}",
                observed_at=datetime.now(UTC),
                actor_id=task.requester_principal_id,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
                detail_code=None,
            )
            return PrepareTaskActivityResult(
                task_id=task.id,
                input_digest=task.input_digest,
                employee_release_checksum=release.checksum,
                input_count=len(inputs),
            )

    async def load_inspection(
        self,
        request: TaskWorkflowInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
    ) -> TaskInspectionSource:
        operation_id = uuid5(_ACTIVITY_NAMESPACE, f"{request.tenant_id}:{request.task_id}:inspect")
        request_hash = _digest(
            {
                "schema_version": request.schema_version,
                "tenant_id": str(request.tenant_id),
                "task_id": str(request.task_id),
                "workflow_id": workflow_id,
            }
        )
        async with self._session_factory() as session, session.begin():
            task, _, employee, inputs = await _validated_task(
                session, request, workflow_id=workflow_id, run_id=run_id
            )
            primary = next((item for item in inputs if item.input_role == "primary"), None)
            if primary is None:
                raise ResourceNotFound("primary task input is missing")
            version = await session.scalar(
                select(ArtifactVersion).where(
                    ArtifactVersion.tenant_id == request.tenant_id,
                    ArtifactVersion.artifact_id == primary.artifact_id,
                    ArtifactVersion.version == primary.artifact_version,
                    ArtifactVersion.storage_status == "available",
                    ArtifactVersion.scan_status.in_(("not_scanned", "clean")),
                )
            )
            if version is None:
                raise ResourceNotFound("task input artifact version is unavailable")
            manifest_artifact = task.input_manifest["artifact"]
            if not isinstance(manifest_artifact, dict) or (
                manifest_artifact.get("expected_checksum") != version.checksum
                or manifest_artifact.get("size_bytes") != version.size_bytes
                or manifest_artifact.get("media_type") != version.media_type
            ):
                raise InvalidMutation("task input no longer matches ArtifactVersion")
            operation = await session.scalar(
                select(ActivityOperation)
                .where(
                    ActivityOperation.tenant_id == request.tenant_id,
                    ActivityOperation.operation_id == operation_id,
                )
                .with_for_update()
            )
            existing_result = None
            if operation is None:
                session.add(
                    ActivityOperation(
                        tenant_id=request.tenant_id,
                        operation_id=operation_id,
                        task_id=request.task_id,
                        operation_type="inspect_artifact",
                        target_type="artifact_version",
                        target_id=primary.artifact_id,
                        request_hash=request_hash,
                        state="claimed",
                        external_receipt=None,
                        result_digest=None,
                        first_run_id=run_id,
                        completed_run_id=None,
                        attempt_count=1,
                    )
                )
            else:
                if operation.request_hash != request_hash:
                    raise ResourceConflict("activity operation request changed")
                operation.attempt_count += 1
                if operation.state == "applied" and operation.external_receipt is not None:
                    existing_result = InspectTaskArtifactResult.model_validate(
                        operation.external_receipt
                    )
            await session.flush()
            return TaskInspectionSource(
                operation_id=operation_id,
                request_hash=request_hash,
                tenant_id=request.tenant_id,
                task_id=request.task_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                requester_principal_id=task.requester_principal_id,
                employee_principal_id=employee.principal_id,
                source_artifact_id=version.artifact_id,
                source_artifact_version=version.version,
                object_key=version.object_key,
                checksum=version.checksum,
                size_bytes=version.size_bytes,
                media_type=version.media_type,
                existing_result=existing_result,
            )

    async def commit_inspection(
        self,
        request: TaskWorkflowInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
        source: TaskInspectionSource,
        output_object_key: str,
        output_checksum: str,
        output_size_bytes: int,
        content_summary: dict[str, object],
    ) -> InspectTaskArtifactResult:
        output_artifact_id = uuid5(
            _ACTIVITY_NAMESPACE, f"{request.tenant_id}:{request.task_id}:output"
        )
        evidence_id = uuid5(_ACTIVITY_NAMESPACE, f"{request.tenant_id}:{request.task_id}:evidence")
        result = InspectTaskArtifactResult(
            task_id=request.task_id,
            source_artifact_id=source.source_artifact_id,
            source_artifact_version=source.source_artifact_version,
            output_artifact_id=output_artifact_id,
            output_artifact_version=1,
            evidence_id=evidence_id,
            source_checksum=source.checksum,
            output_checksum=output_checksum,
            byte_count=source.size_bytes,
            content_summary=content_summary,
            operation_id=source.operation_id,
        )
        async with self._session_factory() as session, session.begin():
            task, _, employee, _ = await _validated_task(
                session, request, workflow_id=workflow_id, run_id=run_id
            )
            operation = await session.scalar(
                select(ActivityOperation)
                .where(
                    ActivityOperation.tenant_id == request.tenant_id,
                    ActivityOperation.operation_id == source.operation_id,
                )
                .with_for_update()
            )
            if operation is None or operation.request_hash != source.request_hash:
                raise ResourceConflict("activity operation claim is invalid")
            if operation.state == "applied":
                if operation.external_receipt is None:
                    raise ResourceConflict("applied activity operation has no receipt")
                return InspectTaskArtifactResult.model_validate(operation.external_receipt)
            if operation.state != "claimed":
                raise ResourceConflict("activity operation is not claimable")
            artifact = await session.scalar(
                select(Artifact).where(
                    Artifact.tenant_id == request.tenant_id,
                    Artifact.id == output_artifact_id,
                )
            )
            if artifact is not None:
                raise ResourceConflict("deterministic output artifact exists without receipt")
            artifact = Artifact(
                id=output_artifact_id,
                tenant_id=request.tenant_id,
                workspace_id=task.workspace_id,
                business_key=f"task-{task.id.hex}-verification",
                title=f"Verification result for {task.business_key}",
                status="active",
                current_version=None,
                version=1,
                created_by=employee.principal_id,
                updated_by=employee.principal_id,
            )
            version = ArtifactVersion(
                tenant_id=request.tenant_id,
                artifact_id=output_artifact_id,
                version=1,
                object_key=output_object_key,
                checksum=output_checksum,
                size_bytes=output_size_bytes,
                media_type="application/json",
                storage_status="available",
                scan_status="clean",
                created_by=employee.principal_id,
            )
            evidence = Evidence(
                id=evidence_id,
                tenant_id=request.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                source_kind="workflow_activity",
                source=f"temporal://{workflow_id}/{run_id}/inspect_artifact",
                request_id=str(source.operation_id),
                service_or_model_version="gridcrew-m2-file-verifier-v1",
                data_time=datetime.now(UTC),
                checksum=output_checksum,
                verification_status="verified",
                verification_details={
                    "source_artifact_id": str(source.source_artifact_id),
                    "source_artifact_version": source.source_artifact_version,
                    "source_checksum": source.checksum,
                    "source_size_bytes": source.size_bytes,
                    "output_checksum": output_checksum,
                    "operation_id": str(source.operation_id),
                },
                schema_version=1,
                actor_id=employee.principal_id,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
            )
            session.add_all([artifact, version, evidence])
            await session.flush()
            artifact.current_version = 1
            session.add_all(
                [
                    ArtifactEvidenceLink(
                        id=uuid4(),
                        tenant_id=request.tenant_id,
                        artifact_id=output_artifact_id,
                        artifact_version=1,
                        evidence_id=evidence_id,
                        relation_type="verification_result",
                        status="active",
                        created_by=employee.principal_id,
                    ),
                    TaskDeliverable(
                        tenant_id=request.tenant_id,
                        task_id=request.task_id,
                        artifact_id=output_artifact_id,
                        artifact_version=1,
                        relation_type="verification_result",
                    ),
                ]
            )
            receipt = cast(dict[str, object], result.model_dump(mode="json"))
            operation.state = "applied"
            operation.external_receipt = receipt
            operation.result_digest = _digest(receipt)
            operation.completed_run_id = run_id
            operation.outcome_verified_at = datetime.now(UTC)
            await _append_deliverable_event(
                session,
                task=task,
                actor_id=employee.principal_id,
                request=request,
                result=result,
            )
            await _append_execution_event(
                session,
                tenant_id=request.tenant_id,
                task_id=request.task_id,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                state="result_committed",
                progress=90,
                source="workflow_activity",
                source_event_id=f"activity:inspect:{source.operation_id}",
                observed_at=datetime.now(UTC),
                actor_id=employee.principal_id,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
                detail_code=None,
            )
            await session.flush()
            return result

    async def record_result(
        self,
        payload: RecordTaskResultInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
    ) -> PrepareTaskActivityResult:
        request = payload.request
        async with self._session_factory() as session, session.begin():
            task, release, _, inputs = await _validated_task(
                session, request, workflow_id=workflow_id, run_id=run_id
            )
            deliverable = await session.scalar(
                select(TaskDeliverable).where(
                    TaskDeliverable.tenant_id == request.tenant_id,
                    TaskDeliverable.task_id == request.task_id,
                    TaskDeliverable.artifact_id == payload.result.output_artifact_id,
                    TaskDeliverable.artifact_version == payload.result.output_artifact_version,
                    TaskDeliverable.relation_type == "verification_result",
                )
            )
            if deliverable is None:
                raise ResourceNotFound("task deliverable is not committed")
            await _append_execution_event(
                session,
                tenant_id=request.tenant_id,
                task_id=request.task_id,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                state="result_recorded",
                progress=95,
                source="workflow_activity",
                source_event_id=f"activity:record:{payload.result.operation_id}",
                observed_at=datetime.now(UTC),
                actor_id=task.requester_principal_id,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
                detail_code=None,
            )
            return PrepareTaskActivityResult(
                task_id=task.id,
                input_digest=task.input_digest,
                employee_release_checksum=release.checksum,
                input_count=len(inputs),
            )


async def _validated_task(
    session: AsyncSession,
    request: TaskWorkflowInput,
    *,
    workflow_id: str,
    run_id: str,
) -> tuple[Task, EmployeeRelease, DigitalEmployee, list[TaskInputArtifact]]:
    task = await session.scalar(
        select(Task).where(Task.tenant_id == request.tenant_id, Task.id == request.task_id)
    )
    if task is None:
        raise ResourceNotFound("task not found")
    chain = await session.scalar(
        select(WorkflowExecutionChain).where(
            WorkflowExecutionChain.tenant_id == request.tenant_id,
            WorkflowExecutionChain.task_id == request.task_id,
            WorkflowExecutionChain.workflow_id == workflow_id,
            WorkflowExecutionChain.current_run_id == run_id,
        )
    )
    release = await session.scalar(
        select(EmployeeRelease).where(
            EmployeeRelease.tenant_id == request.tenant_id,
            EmployeeRelease.id == task.employee_release_id,
            EmployeeRelease.status == "executable",
        )
    )
    employee = (
        await session.scalar(
            select(DigitalEmployee).where(
                DigitalEmployee.tenant_id == request.tenant_id,
                DigitalEmployee.id == release.digital_employee_id,
                DigitalEmployee.status == "active",
            )
        )
        if release is not None
        else None
    )
    inputs = list(
        (
            await session.scalars(
                select(TaskInputArtifact).where(
                    TaskInputArtifact.tenant_id == request.tenant_id,
                    TaskInputArtifact.task_id == request.task_id,
                )
            )
        ).all()
    )
    if chain is None:
        raise RuntimeError("workflow execution reference is pending acknowledgement")
    if release is None or employee is None or not inputs:
        raise InvalidMutation("task execution facts are not executable")
    if _snapshot_checksum(release.snapshot) != release.checksum:
        raise InvalidMutation("employee release snapshot checksum is invalid")
    if (
        release.input_schema != BUILTIN_TASK_INPUT_SCHEMA
        or release.output_schema != BUILTIN_TASK_OUTPUT_SCHEMA
    ):
        raise InvalidMutation("employee release verifier schema is incompatible")
    if task.input_digest != _digest(task.input_manifest):
        raise InvalidMutation("task input manifest digest is invalid")
    manifest = task.input_manifest
    artifact_input = manifest.get("artifact")
    if (
        set(manifest) != {"schema_version", "artifact", "require_approval"}
        or manifest["schema_version"] != 1
        or manifest["require_approval"] is not False
        or not isinstance(artifact_input, dict)
        or set(artifact_input) != {"id", "version", "expected_checksum", "size_bytes", "media_type"}
        or len(inputs) != 1
        or inputs[0].input_role != "primary"
        or artifact_input["id"] != str(inputs[0].artifact_id)
        or artifact_input["version"] != inputs[0].artifact_version
    ):
        raise InvalidMutation("task input does not match the frozen verifier contract")
    return task, release, employee, inputs


async def _append_deliverable_event(
    session: AsyncSession,
    *,
    task: Task,
    actor_id: UUID,
    request: TaskWorkflowInput,
    result: InspectTaskArtifactResult,
) -> None:
    now = datetime.now(UTC)
    summary: dict[str, object] = {
        "artifact_id": str(result.output_artifact_id),
        "artifact_version": result.output_artifact_version,
        "evidence_id": str(result.evidence_id),
        "source_checksum": result.source_checksum,
        "output_checksum": result.output_checksum,
        "operation_id": str(result.operation_id),
    }
    session.add_all(
        [
            AuditEvent(
                id=uuid4(),
                tenant_id=task.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                actor_id=actor_id,
                actor_type="digital_employee",
                action="task:deliver_result",
                object_type="task",
                object_id=task.id,
                before_summary=None,
                after_summary=summary,
                reason="deterministic file verification result",
                result="success",
                policy_versions=["m2:file-verifier-v1"],
                schema_version=1,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
                occurred_at=now,
            ),
            OutboxEvent(
                event_id=uuid4(),
                event_type="gridcrew.task.result_delivered.v1",
                schema_version=1,
                tenant_id=task.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                actor_id=actor_id,
                actor_type="digital_employee",
                occurred_at=now,
                producer="gridcrew-worker-artifact",
                correlation_id=request.correlation_id,
                causation_id=None,
                trace_id=request.trace_id,
                idempotency_key=f"task-deliverable:{result.operation_id}",
                aggregate_type="task",
                aggregate_id=task.id,
                aggregate_version=task.version,
                payload={
                    "aggregate_id": str(task.id),
                    "aggregate_version": task.version,
                    "result": summary,
                },
                status="pending",
                attempt_count=0,
                available_at=now,
            ),
        ]
    )


def _snapshot_checksum(snapshot: dict[str, object]) -> str:
    return _digest(snapshot)


def _digest(value: dict[str, object]) -> str:
    encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()
