"""Trusted Task Activity facts and idempotent Artifact/Evidence commit."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from gridcrew_application import (
    Action,
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationService,
    InvalidMutation,
    ResourceAttributes,
    ResourceConflict,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.execution import (
    BUILTIN_TASK_INPUT_SCHEMA,
    BUILTIN_TASK_OUTPUT_SCHEMA,
)
from gridcrew_contracts import (
    ApprovalWorkflowOutcome,
    InspectTaskArtifactResult,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    StageTaskArtifactResult,
    TaskWorkflowInput,
    approval_subject_digest,
)
from gridcrew_contracts.execution import TaskRiskLevel
from gridcrew_domain import ActorType
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.authorization import SqlAuthorizationReader, SqlSecurityAuditWriter
from gridcrew_persistence.dispatch import _append_execution_event
from gridcrew_persistence.models import (
    ActivityOperation,
    ApprovalDecision,
    ApprovalRound,
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    AuditEvent,
    DigitalEmployee,
    EmployeeRelease,
    Evidence,
    InputRevision,
    OutboxEvent,
    Principal,
    Task,
    TaskDeliverable,
    TaskInputArtifact,
    TenantMembership,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_agent_preparation import SqlTaskAgentPreparer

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
    approval_required: bool


class SqlTaskActivityStore:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        *,
        agent_preparer: SqlTaskAgentPreparer | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._authorization = authorization
        self._agent_preparer = agent_preparer

    @classmethod
    def from_engine(
        cls, engine: AsyncEngine, *, agent_preparer: SqlTaskAgentPreparer | None = None
    ) -> SqlTaskActivityStore:
        return cls(
            async_sessionmaker(engine, expire_on_commit=False),
            AuthorizationService(
                SqlAuthorizationReader.from_engine(engine),
                SqlSecurityAuditWriter.from_engine(engine),
            ),
            agent_preparer=agent_preparer,
        )

    async def prepare_task(
        self,
        request: TaskWorkflowInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
    ) -> PrepareTaskActivityResult:
        if self._agent_preparer is not None:
            async with self._session_factory() as session:
                source = await session.scalar(
                    select(EmployeeRelease.source_kind)
                    .join(
                        Task,
                        (Task.tenant_id == EmployeeRelease.tenant_id)
                        & (Task.employee_release_id == EmployeeRelease.id),
                    )
                    .where(Task.tenant_id == request.tenant_id, Task.id == request.task_id)
                )
            if source == "assembly":
                return await self._agent_preparer.prepare_task(
                    request, namespace=namespace, workflow_id=workflow_id, run_id=run_id
                )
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
                run_sequence=request.projection_sequence,
            )
            return PrepareTaskActivityResult(
                task_id=task.id,
                input_digest=task.input_digest,
                employee_release_checksum=release.checksum,
                input_count=len(inputs),
                requester_principal_id=task.requester_principal_id,
                approval_required=task.input_manifest["require_approval"] is True,
                risk_level=cast(TaskRiskLevel, task.risk_level),
                approver_principal_id=UUID(str(task.input_manifest["approver_principal_id"]))
                if task.input_manifest["require_approval"] is True
                else None,
                escalation_principal_id=UUID(str(task.input_manifest["escalation_principal_id"]))
                if "escalation_principal_id" in task.input_manifest
                else None,
            )

    async def load_inspection(
        self,
        request: TaskWorkflowInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
    ) -> TaskInspectionSource:
        operation_id = inspection_operation_id(request)
        request_hash = inspection_request_hash(request, workflow_id)
        async with self._session_factory() as session, session.begin():
            await lock_inspection_operation(session, operation_id)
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
                if (
                    operation.request_hash != request_hash
                    or operation.task_id != request.task_id
                    or operation.operation_type != "inspect_artifact"
                    or operation.target_type != "artifact_version"
                    or operation.target_id != primary.artifact_id
                ):
                    raise ResourceConflict("activity operation request changed")
                if operation.state not in {"claimed", "applied"}:
                    raise ResourceConflict("activity operation is fenced from delivery")
                if operation.state == "claimed" and operation.external_receipt is not None:
                    raise ResourceConflict("unapplied operation has an unexpected receipt")
                operation.attempt_count += 1
                if operation.state == "applied":
                    existing_result = _verified_operation_result(operation, request)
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
                approval_required=task.input_manifest["require_approval"] is True,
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
        approved: ApprovalWorkflowOutcome | None = None,
        stage: StageTaskArtifactResult | None = None,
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
        if stage is not None and content_summary != stage.content_summary:
            raise InvalidMutation("staged content summary differs from the committed result")
        if approved is not None:
            await self._reauthorize_delivery(request, source, approved)
        async with self._session_factory() as session, session.begin():
            await lock_inspection_operation(session, source.operation_id)
            task, _, employee, _ = await _validated_task(
                session, request, workflow_id=workflow_id, run_id=run_id
            )
            if task.input_manifest["require_approval"] is True:
                if approved is None or stage is None:
                    raise InvalidMutation("approval-gated result has no verified approval")
                await _verify_delivery_approval(
                    session,
                    task=task,
                    source=source,
                    approved=approved,
                    stage=stage,
                    output_checksum=output_checksum,
                    output_size_bytes=output_size_bytes,
                )
            elif approved is not None or stage is not None:
                raise InvalidMutation("ungated Task cannot claim an approval")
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
                return _verified_operation_result(operation, request)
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
                run_sequence=request.projection_sequence,
            )
            await session.flush()
            return result

    async def _reauthorize_delivery(
        self,
        request: TaskWorkflowInput,
        source: TaskInspectionSource,
        approved: ApprovalWorkflowOutcome,
    ) -> None:
        # Scheduled Tasks have a service requester, never a human identity
        # fabricated from its UUID. Resolve the current trusted, scoped fact;
        # the existing authorization reader still validates active membership,
        # service identity, grants and scope immediately before the write.
        async with self._session_factory() as session:
            requester_type = await session.scalar(
                select(Principal.actor_type)
                .join(TenantMembership, TenantMembership.principal_id == Principal.id)
                .where(
                    Principal.id == source.requester_principal_id,
                    TenantMembership.tenant_id == request.tenant_id,
                )
            )
        if requester_type not in {ActorType.HUMAN.value, ActorType.SERVICE.value}:
            raise InvalidMutation("delivery requester identity is invalid")
        checks = (
            (
                source.requester_principal_id,
                ActorType(requester_type),
                Action.TASK_CREATE,
                "task",
                request.task_id,
            ),
            (
                approved.decided_by,
                ActorType.HUMAN,
                Action.APPROVAL_DECIDE,
                "approval",
                approved.approval_id,
            ),
        )
        for principal_id, actor_type, action, resource_type, resource_id in checks:
            _, decision = await self._authorization.authorize_with_snapshot(
                principal_id=principal_id,
                actor_type=actor_type,
                authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
                tenant_id=request.tenant_id,
                request=AuthorizationRequest(
                    action=action.value,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    scope=ResourceScope(
                        request.tenant_id,
                        organization_id=source.organization_id,
                        workspace_id=source.workspace_id,
                    ),
                ),
                resource=ResourceAttributes(),
                source_fingerprint="internal:approved-delivery",
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
            )
            if not decision.allowed:
                raise InvalidMutation("delivery authorization was revoked")

    async def authorize_approved_write(
        self,
        request: TaskWorkflowInput,
        *,
        workflow_id: str,
        run_id: str,
        source: TaskInspectionSource,
        approved: ApprovalWorkflowOutcome,
        stage: StageTaskArtifactResult,
        output_checksum: str,
        output_size_bytes: int,
    ) -> None:
        """Check live authority and the durable decision before the S3 write."""

        await self._reauthorize_delivery(request, source, approved)
        async with self._session_factory() as session, session.begin():
            task, _, _, _ = await _validated_task(
                session, request, workflow_id=workflow_id, run_id=run_id
            )
            await _verify_delivery_approval(
                session,
                task=task,
                source=source,
                approved=approved,
                stage=stage,
                output_checksum=output_checksum,
                output_size_bytes=output_size_bytes,
            )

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
                run_sequence=request.projection_sequence,
            )
            return PrepareTaskActivityResult(
                task_id=task.id,
                input_digest=task.input_digest,
                employee_release_checksum=release.checksum,
                input_count=len(inputs),
            )


def _verified_operation_result(
    operation: ActivityOperation, request: TaskWorkflowInput
) -> InspectTaskArtifactResult:
    receipt = operation.external_receipt
    if receipt is None or operation.result_digest != _digest(receipt):
        raise ResourceConflict("applied activity operation has no verifiable receipt")
    try:
        result = InspectTaskArtifactResult.model_validate(receipt)
    except ValidationError as error:
        raise ResourceConflict("applied activity operation receipt is invalid") from error
    if (
        operation.task_id != request.task_id
        or result.task_id != request.task_id
        or result.operation_id != operation.operation_id
    ):
        raise ResourceConflict("activity receipt belongs to another operation")
    return result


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
        select(WorkflowExecutionChain)
        .where(
            WorkflowExecutionChain.tenant_id == request.tenant_id,
            WorkflowExecutionChain.task_id == request.task_id,
            WorkflowExecutionChain.workflow_id == workflow_id,
            WorkflowExecutionChain.current_run_id == run_id,
        )
        .with_for_update()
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
    run = await session.scalar(
        select(WorkflowExecutionRun).where(
            WorkflowExecutionRun.tenant_id == request.tenant_id,
            WorkflowExecutionRun.task_id == request.task_id,
            WorkflowExecutionRun.run_id == run_id,
        )
    )
    if run is None or run.close_status is not None:
        raise ResourceConflict("a late Activity cannot mutate a verified closed Run")
    if release is None or employee is None or not inputs:
        raise InvalidMutation("task execution facts are not executable")
    if release.source_kind != "acceptance_import":
        raise InvalidMutation("assembly releases require their qualified Activity path")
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
    approval_required = manifest.get("require_approval") is True
    required_keys = {"schema_version", "artifact", "require_approval"}
    if approval_required:
        required_keys.add("approver_principal_id")
    allowed_keys = required_keys | ({"escalation_principal_id"} if approval_required else set())
    if (
        not required_keys <= set(manifest) <= allowed_keys
        or manifest["schema_version"] != 1
        or type(manifest["require_approval"]) is not bool
        or (approval_required and not _valid_principal_id(manifest["approver_principal_id"]))
        or (
            approval_required
            and manifest["approver_principal_id"] == str(task.requester_principal_id)
        )
        or (
            "escalation_principal_id" in manifest
            and not _valid_principal_id(manifest["escalation_principal_id"])
        )
        or not isinstance(artifact_input, dict)
        or set(artifact_input) != {"id", "version", "expected_checksum", "size_bytes", "media_type"}
        or len(inputs) != 1
        or inputs[0].input_role != "primary"
        or artifact_input["id"] != str(inputs[0].artifact_id)
        or artifact_input["version"] != inputs[0].artifact_version
    ):
        raise InvalidMutation("task input does not match the frozen verifier contract")
    return task, release, employee, inputs


async def _verify_delivery_approval(
    session: AsyncSession,
    *,
    task: Task,
    source: TaskInspectionSource,
    approved: ApprovalWorkflowOutcome,
    stage: StageTaskArtifactResult,
    output_checksum: str,
    output_size_bytes: int,
) -> None:
    if (
        not source.approval_required
        or approved.decision not in {"approved", "conditionally_approved"}
        or approved.decided_by == task.requester_principal_id
        or stage.task_id != task.id
        or stage.source_checksum != source.checksum
        or stage.byte_count != source.size_bytes
        or stage.output_checksum != output_checksum
        or stage.output_size_bytes != output_size_bytes
    ):
        raise InvalidMutation("approval does not authorize this staged result")
    round_record = await session.scalar(
        select(ApprovalRound)
        .where(
            ApprovalRound.tenant_id == task.tenant_id,
            ApprovalRound.approval_id == approved.approval_id,
            ApprovalRound.round == approved.round,
        )
        .with_for_update()
    )
    decision = await session.scalar(
        select(ApprovalDecision).where(
            ApprovalDecision.tenant_id == task.tenant_id,
            ApprovalDecision.approval_id == approved.approval_id,
            ApprovalDecision.round == approved.round,
            ApprovalDecision.command_id == approved.command_id,
        )
    )
    if round_record is None or decision is None:
        raise InvalidMutation("approval decision is not durable")
    if (
        round_record.target_action != "task:deliver_result"
        or round_record.risk_level != task.risk_level
        or round_record.subject_digest != approved.subject_digest
        or round_record.approver_principal_id != approved.decided_by
        or round_record.status_view != approved.decision
        or decision.decision != approved.decision
        or decision.decided_by != approved.decided_by
        or decision.decided_at != approved.decided_at
        or decision.authorization_result.get("allowed") is not True
        or decision.conditions
        != (approved.conditions.model_dump(exclude_none=True) if approved.conditions else {})
    ):
        raise InvalidMutation("approval decision no longer matches its subject")
    latest_revision = await session.scalar(
        select(InputRevision)
        .where(InputRevision.tenant_id == task.tenant_id, InputRevision.task_id == task.id)
        .order_by(InputRevision.round.desc(), InputRevision.revision.desc())
        .limit(1)
    )
    revision_id = latest_revision.id if latest_revision else None
    input_digest = latest_revision.input_digest if latest_revision else task.input_digest
    if round_record.input_revision_id != revision_id:
        raise InvalidMutation("approved input was superseded")
    expected_digest = approval_subject_digest(
        tenant_id=task.tenant_id,
        task_id=task.id,
        round=approved.round,
        input_digest=input_digest,
        input_revision_id=revision_id,
        source_checksum=source.checksum,
        output_checksum=output_checksum,
        output_size_bytes=output_size_bytes,
    )
    if expected_digest != approved.subject_digest:
        raise InvalidMutation("approved subject digest is stale")
    if approved.conditions is not None:
        if (
            approved.conditions.require_source_checksum is not None
            and approved.conditions.require_source_checksum != source.checksum
        ) or (
            approved.conditions.max_output_bytes is not None
            and output_size_bytes > approved.conditions.max_output_bytes
        ):
            raise InvalidMutation("approval conditions are not satisfied")


def _valid_principal_id(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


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


def inspection_operation_id(request: TaskWorkflowInput) -> UUID:
    return uuid5(_ACTIVITY_NAMESPACE, f"{request.tenant_id}:{request.task_id}:inspect")


def inspection_request_hash(request: TaskWorkflowInput, workflow_id: str) -> str:
    return _digest(
        {
            "schema_version": request.schema_version,
            "tenant_id": str(request.tenant_id),
            "task_id": str(request.task_id),
            "workflow_id": workflow_id,
        }
    )


async def lock_inspection_operation(session: AsyncSession, operation_id: UUID) -> None:
    # Lock even an absent claim so cancellation can fence a not-yet-started attempt.
    key = int.from_bytes(hashlib.sha256(operation_id.bytes).digest()[:8], signed=True)
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def _digest(value: dict[str, object]) -> str:
    encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()
