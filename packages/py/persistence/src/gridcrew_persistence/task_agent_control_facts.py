"""Read committed delivery facts without reviving a closed Activity."""

import hashlib
import json
from dataclasses import dataclass
from uuid import uuid5

from gridcrew_application import (
    ArtifactService,
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceConflict,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.execution import BUILTIN_TASK_WORKFLOW
from gridcrew_application.policy import Action
from gridcrew_application.task_delivery import (
    task_delivery_operation_id,
    task_delivery_request_hash,
)
from gridcrew_contracts import InspectTaskArtifactResult, TaskWorkflowInput
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot, assembly_bytes
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_contracts.task_delivery import (
    TASK_DELIVERY_KIND,
    TASK_DELIVERY_SOURCE,
    TaskAgentDeliveryEvidence,
)
from gridcrew_contracts.task_delivery_reader import parse_task_delivery
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import (
    ActivityOperation,
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    DigitalEmployee,
    EmployeeRelease,
    Evidence,
    Principal,
    Task,
    TaskDeliverable,
    TenantMembership,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.selected_permissions import require_current_actions


@dataclass(frozen=True, slots=True)
class TaskDeliveryContext:
    """Originals needed to read an already committed delivery independently of Activity state."""

    task: Task
    release: EmployeeRelease
    manifest: TaskAgentInputManifest
    chain: WorkflowExecutionChain


@dataclass(frozen=True, slots=True)
class TaskAgentControlContext:
    task: Task
    release: EmployeeRelease
    employee: DigitalEmployee
    actor: Principal
    membership: TenantMembership
    manifest: TaskAgentInputManifest
    chain: WorkflowExecutionChain
    run: WorkflowExecutionRun


async def task_control_context(
    session: AsyncSession,
    request: TaskWorkflowInput,
    *,
    namespace: str,
    workflow_id: str,
    run_id: str,
) -> TaskAgentControlContext:
    return await _task_control_context(
        session,
        request,
        namespace=namespace,
        workflow_id=workflow_id,
        run_id=run_id,
        allow_closed_cleanup_read=False,
    )


async def completed_task_control_context(
    session: AsyncSession,
    request: TaskWorkflowInput,
    *,
    namespace: str,
    workflow_id: str,
    run_id: str,
) -> TaskAgentControlContext:
    return await _task_control_context(
        session,
        request,
        namespace=namespace,
        workflow_id=workflow_id,
        run_id=run_id,
        allow_closed_cleanup_read=True,
    )


async def _task_control_context(
    session: AsyncSession,
    request: TaskWorkflowInput,
    *,
    namespace: str,
    workflow_id: str,
    run_id: str,
    allow_closed_cleanup_read: bool = False,
) -> TaskAgentControlContext:
    if request.projection_sequence is None:
        raise InvalidMutation("Agent control requires its original ordered Workflow request")
    task = await session.scalar(
        select(Task).where(Task.tenant_id == request.tenant_id, Task.id == request.task_id)
    )
    chain = await session.scalar(
        select(WorkflowExecutionChain)
        .where(
            WorkflowExecutionChain.tenant_id == request.tenant_id,
            WorkflowExecutionChain.task_id == request.task_id,
            WorkflowExecutionChain.namespace == namespace,
            WorkflowExecutionChain.workflow_id == workflow_id,
            WorkflowExecutionChain.current_run_id == run_id,
        )
        .with_for_update()
    )
    run = await session.scalar(
        select(WorkflowExecutionRun).where(
            WorkflowExecutionRun.tenant_id == request.tenant_id,
            WorkflowExecutionRun.task_id == request.task_id,
            WorkflowExecutionRun.run_id == run_id,
        )
    )
    generation = request.run_generation
    if (
        task is None
        or chain is None
        or run is None
        or (
            chain.current_generation != generation
            or run.run_generation != generation
            or (
                run.close_status is not None
                and not (allow_closed_cleanup_read and run.close_status in {"cancelled", "failed"})
            )
            or (
                run.closed_at is not None
                and not (allow_closed_cleanup_read and run.close_status in {"cancelled", "failed"})
            )
            or chain.workflow_type != BUILTIN_TASK_WORKFLOW
        )
    ):
        raise ResourceConflict("Agent control requires the exact current open Task Run")
    release = await session.scalar(
        select(EmployeeRelease).where(
            EmployeeRelease.tenant_id == task.tenant_id,
            EmployeeRelease.id == task.employee_release_id,
        )
    )
    if release is None or release.source_kind != "assembly":
        raise InvalidMutation("Agent control requires its original assembled Release")
    try:
        snapshot = AssembledReleaseSnapshot.model_validate_json(
            json.dumps(release.snapshot), strict=True
        )
        manifest = TaskAgentInputManifest.model_validate_json(
            json.dumps(task.input_manifest), strict=True
        )
    except ValidationError:
        raise InvalidMutation("Agent control immutable Task or Release is invalid") from None
    employee = await session.scalar(
        select(DigitalEmployee).where(
            DigitalEmployee.tenant_id == task.tenant_id,
            DigitalEmployee.id == release.digital_employee_id,
        )
    )
    actor = await session.get(Principal, manifest.execution_principal_id)
    membership = await session.scalar(
        select(TenantMembership).where(
            TenantMembership.tenant_id == task.tenant_id,
            TenantMembership.principal_id == manifest.execution_principal_id,
        )
    )
    if employee is None or actor is None or membership is None:
        raise ResourceNotFound("Agent control fixed execution identity is unavailable")
    if (
        payload_checksum(snapshot.model_dump(mode="json")) != release.checksum
        or (snapshot.employee_id, snapshot.release_version)
        != (employee.id, release.release_version)
        or manifest.employee_id != employee.id
        or (snapshot.scope.tenant_id, snapshot.scope.organization_id)
        != (task.tenant_id, task.organization_id)
        or snapshot.scope.workspace_id not in {None, task.workspace_id}
        or snapshot.workflow.type != chain.workflow_type
        or snapshot.workflow.build_id != chain.worker_build_id
        or run.worker_build_id != chain.worker_build_id
        or actor.id != manifest.execution_principal_id
        or actor.actor_type not in {"service", "digital_employee"}
    ):
        raise InvalidMutation("Agent control Task, Release or execution identity differs")
    return TaskAgentControlContext(task, release, employee, actor, membership, manifest, chain, run)


async def task_delivery_operation(
    session: AsyncSession, context: TaskAgentControlContext | TaskDeliveryContext
) -> ActivityOperation | None:
    task, chain = context.task, context.chain
    identity = task_delivery_operation_id(task.tenant_id, task.id)
    operation = await session.scalar(
        select(ActivityOperation)
        .where(
            ActivityOperation.tenant_id == task.tenant_id,
            ActivityOperation.operation_id == identity,
        )
        .with_for_update()
    )
    if operation is not None and (
        operation.task_id,
        operation.operation_type,
        operation.target_type,
        operation.target_id,
        operation.request_hash,
    ) != (
        task.id,
        "agent_delivery",
        "task",
        task.id,
        task_delivery_request_hash(task.tenant_id, task.id, chain.workflow_id),
    ):
        raise ResourceConflict("Agent delivery operation belongs to another business subject")
    return operation


@dataclass(frozen=True, slots=True)
class TaskAgentDeliveredFacts:
    result: InspectTaskArtifactResult
    proof: TaskAgentDeliveryEvidence
    evidence: Evidence
    artifact: Artifact
    version: ArtifactVersion
    link: ArtifactEvidenceLink


async def delivered_facts(
    session: AsyncSession,
    context: TaskAgentControlContext | TaskDeliveryContext,
    operation: ActivityOperation | None,
) -> TaskAgentDeliveredFacts | None:
    task = context.task
    identity = task_delivery_operation_id(task.tenant_id, task.id)
    evidence = await session.scalar(
        select(Evidence).where(
            Evidence.tenant_id == task.tenant_id, Evidence.id == uuid5(identity, "evidence")
        )
    )
    delivered = await session.scalar(
        select(TaskDeliverable).where(
            TaskDeliverable.tenant_id == task.tenant_id,
            TaskDeliverable.task_id == task.id,
            TaskDeliverable.relation_type == "agent_result",
        )
    )
    if operation is None or operation.external_receipt is None:
        if (
            evidence is not None
            or delivered is not None
            or (
                operation is not None
                and (
                    operation.state == "applied"
                    or operation.result_digest is not None
                    or operation.completed_run_id is not None
                )
            )
        ):
            raise ResourceConflict("Agent delivery has incomplete or orphan committed facts")
        return None
    try:
        result = InspectTaskArtifactResult.model_validate_json(
            json.dumps(operation.external_receipt), strict=True
        )
        if evidence is None:
            raise ResourceConflict("Agent delivery protected Evidence is missing")
        doc = TaskAgentDeliveryEvidence.model_validate_json(
            json.dumps(evidence.verification_details), strict=True
        )
    except ValidationError:
        raise ResourceConflict("Agent delivery receipt or protected Evidence is invalid") from None
    link = await session.scalar(
        select(ArtifactEvidenceLink).where(
            ArtifactEvidenceLink.tenant_id == task.tenant_id,
            ArtifactEvidenceLink.id == uuid5(identity, "link"),
        )
    )
    artifact = await session.scalar(
        select(Artifact)
        .where(Artifact.tenant_id == task.tenant_id, Artifact.id == doc.output.artifact_id)
        .with_for_update()
    )
    version = await session.scalar(
        select(ArtifactVersion).where(
            ArtifactVersion.tenant_id == task.tenant_id,
            ArtifactVersion.artifact_id == doc.output.artifact_id,
            ArtifactVersion.version == doc.output.artifact_version,
        )
    )
    if link is None or artifact is None or version is None or delivered is None:
        raise ResourceConflict("Agent delivery output graph is incomplete")
    published_run = await session.scalar(
        select(WorkflowExecutionRun).where(
            WorkflowExecutionRun.tenant_id == task.tenant_id,
            WorkflowExecutionRun.task_id == task.id,
            WorkflowExecutionRun.run_id == doc.binding.run_id,
            WorkflowExecutionRun.run_generation == doc.binding.run_generation,
        )
    )
    if published_run is None or (
        published_run.worker_build_id != doc.binding.workflow_build_id
        or doc.binding.run_generation > context.chain.current_generation
    ):
        raise ResourceConflict("Agent delivery has no matching original Task Run")
    if (
        operation.result_digest != payload_checksum(operation.external_receipt)
        or (
            doc.scope.tenant_id,
            doc.scope.organization_id,
            doc.scope.workspace_id,
            doc.task_id,
            doc.operation_id,
            doc.actor_principal_id,
            doc.source,
        )
        != (
            task.tenant_id,
            task.organization_id,
            task.workspace_id,
            task.id,
            identity,
            context.manifest.execution_principal_id,
            context.manifest.goal_input,
        )
        or doc.decision.identity.release_checksum != context.release.checksum
        or (
            doc.binding.namespace,
            doc.binding.workflow_id,
            doc.binding.workflow_type,
            doc.binding.workflow_build_id,
        )
        != (
            context.chain.namespace,
            context.chain.workflow_id,
            context.chain.workflow_type,
            context.chain.worker_build_id,
        )
        or (operation.first_run_id, operation.completed_run_id)
        != (doc.binding.run_id, doc.binding.run_id)
        or operation.state == "claimed"
        or (
            evidence.source_kind,
            evidence.source,
            evidence.request_id,
            evidence.service_or_model_version,
            evidence.checksum,
            evidence.verification_status,
            evidence.actor_id,
            evidence.data_time,
            evidence.created_at,
            evidence.organization_id,
            evidence.workspace_id,
            evidence.schema_version,
        )
        != (
            TASK_DELIVERY_KIND,
            TASK_DELIVERY_SOURCE,
            str(identity),
            doc.binding.workflow_build_id,
            payload_checksum(doc.model_dump(mode="json")),
            "verified",
            doc.collector_principal_id,
            doc.delivered_at,
            doc.delivered_at,
            task.organization_id,
            task.workspace_id,
            1,
        )
        or (
            result.task_id,
            result.operation_id,
            result.evidence_id,
            result.source_artifact_id,
            result.source_artifact_version,
            result.source_checksum,
            result.byte_count,
            result.output_artifact_id,
            result.output_artifact_version,
            result.output_checksum,
        )
        != (
            task.id,
            identity,
            evidence.id,
            doc.source.artifact_id,
            doc.source.artifact_version,
            doc.source.checksum,
            doc.source_bytes,
            doc.output.artifact_id,
            doc.output.artifact_version,
            doc.output.checksum,
        )
        or (
            artifact.workspace_id,
            artifact.business_key,
            artifact.created_by,
            artifact.current_version,
        )
        != (
            task.workspace_id,
            "task-agent-delivery-" + identity.hex,
            doc.collector_principal_id,
            doc.output.artifact_version,
        )
        or (
            version.checksum,
            version.size_bytes,
            version.media_type,
            version.storage_status,
            version.created_by,
        )
        != (
            doc.output.checksum,
            doc.output_bytes,
            "application/json",
            "available",
            doc.collector_principal_id,
        )
        or version.scan_status not in {"not_scanned", "clean"}
        or (
            link.artifact_id,
            link.artifact_version,
            link.evidence_id,
            link.relation_type,
            link.created_by,
            link.created_at,
        )
        != (
            doc.output.artifact_id,
            doc.output.artifact_version,
            evidence.id,
            "supports",
            doc.collector_principal_id,
            doc.delivered_at,
        )
        or link.status not in {"active", "revoked"}
        or (delivered.artifact_id, delivered.artifact_version, delivered.created_at)
        != (doc.output.artifact_id, doc.output.artifact_version, doc.delivered_at)
    ):
        raise ResourceConflict("Agent delivery facts differ from their original owned publication")
    return TaskAgentDeliveredFacts(result, doc, evidence, artifact, version, link)


async def read_delivery_for_result(
    context: TaskAgentControlContext,
    facts: TaskAgentDeliveredFacts,
    artifacts: ArtifactService,
    authorization: AuthorizationService,
    request: TaskWorkflowInput,
    *,
    expected_input_digest: str,
) -> None:
    task, doc = context.task, facts.proof
    if (
        context.release.status != "executable"
        or context.employee.status != "active"
        or context.actor.status != "active"
        or facts.artifact.status != "active"
        or facts.link.status != "active"
        or (doc.binding.run_id, doc.binding.run_generation)
        != (context.run.run_id, context.run.run_generation)
        or (
            context.manifest.purpose == "formal"
            and context.actor.id != context.employee.principal_id
        )
        or doc.decision.identity.input_digest != expected_input_digest
    ):
        raise ResourceConflict("Only the current executable Task can record an active delivery")
    subject = AuthorizationSubject(
        context.actor.id,
        ActorType(context.actor.actor_type),
        AuthenticationMethod.TRUSTED_SYSTEM,
        task.tenant_id,
        f"task-agent-result:{task.id}",
        request.correlation_id,
        request.trace_id,
    )
    download = await artifacts.download_bounded(
        subject, doc.output.artifact_id, doc.output.artifact_version, max_bytes=doc.output_bytes
    )
    try:
        manifest = parse_task_delivery(download.content)
    except ValidationError:
        raise ResourceConflict("Committed Agent delivery content is invalid") from None
    if (
        (download.checksum, download.media_type, download.size_bytes)
        != (doc.output.checksum, "application/json", doc.output_bytes)
        or hashlib.sha256(download.content).hexdigest() != doc.output.checksum
        or assembly_bytes(manifest.model_dump(mode="json")) != download.content
        or (
            manifest.task_id,
            manifest.scope,
            manifest.release.object_id,
            manifest.release.version,
            manifest.release.checksum,
            manifest.run_generation,
            manifest.request_checksum,
            manifest.plan.decision,
            manifest.approval,
        )
        != (
            task.id,
            doc.scope,
            context.release.id,
            context.release.release_version,
            context.release.checksum,
            context.run.run_generation,
            doc.request_checksum,
            doc.decision,
            doc.approval,
        )
        or facts.result.content_summary
        != {
            "profile": manifest.profile,
            "step_count": len(manifest.results),
            "tool_operations": manifest.tool_operations,
            "manifest_checksum": doc.output.checksum,
        }
    ):
        raise ResourceConflict("Committed Agent manifest differs from its original publication")
    scope = ResourceScope(task.tenant_id, task.organization_id, task.workspace_id)
    await require_current_actions(
        authorization,
        subject,
        tuple(
            (AuthorizationRequest(action.value, kind, identity, scope), attributes)
            for action, kind, identity, attributes in (
                (
                    Action.EXECUTION_OPERATE,
                    "workflow_execution",
                    task.id,
                    ResourceAttributes(owner_principal_id=task.owner_principal_id),
                ),
                (
                    Action.ARTIFACT_READ,
                    "artifact",
                    doc.output.artifact_id,
                    ResourceAttributes(status=facts.artifact.status),
                ),
                (
                    Action.ARTIFACT_DOWNLOAD,
                    "artifact",
                    doc.output.artifact_id,
                    ResourceAttributes(status=facts.artifact.status),
                ),
                (
                    Action.EVIDENCE_READ,
                    "evidence",
                    facts.evidence.id,
                    ResourceAttributes(status="active"),
                ),
            )
        ),
    )
