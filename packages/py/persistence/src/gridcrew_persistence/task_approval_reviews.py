"""Human-authorized recorded-plan projection, independent of execution availability.

No native permit is fabricated for an HTTP read. The actual approval/Tool paths
continue to recheck live sources and native execution independently.
"""

from typing import Literal, cast
from uuid import UUID, uuid5

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.policy import Action
from gridcrew_application.registry import RegistryService
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceDocument
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.task_agent_approval import Risk
from gridcrew_contracts.task_agent_approval_review import (
    ApprovalReviewCapability,
    ApprovalReviewSource,
    TaskAgentApprovalReview,
)
from gridcrew_contracts.task_agent_approval_round import agent_approval_workflow_input
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.agent_decision_evidence import KIND, SOURCE, _reference
from gridcrew_persistence.input_activities import _latest_revision
from gridcrew_persistence.models import (
    Approval,
    ApprovalRound,
    Artifact,
    ArtifactVersion,
    EmployeeRelease,
    Evidence,
    Task,
)
from gridcrew_persistence.task_agent_approval_assignments import approval_assignment
from gridcrew_persistence.task_agent_approval_documents import load_approval_document


class SqlTaskApprovalReviews:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        registry: RegistryService,
    ) -> None:
        self.sessions, self.authorization, self.registry = sessions, authorization, registry

    async def _require(
        self,
        subject: AuthorizationSubject,
        action: Action,
        kind: str,
        identity: UUID,
        scope: ResourceScope,
        attributes: ResourceAttributes,
    ) -> None:
        context, decision = await self.authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(action.value, kind, identity, scope),
            resource=attributes,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            context is None
            or not decision.allowed
            or (context.tenant_id, context.principal_id, context.actor_type)
            != (subject.tenant_id, subject.principal_id, ActorType.HUMAN)
        ):
            raise AuthorizationDenied("Current approval source read permission is required")

    async def read(
        self, subject: AuthorizationSubject, approval_id: UUID, round: int
    ) -> TaskAgentApprovalReview:
        try:
            return await self._read(subject, approval_id, round)
        except ValidationError:
            raise InvalidMutation("Recorded approval facts are invalid") from None

    async def _read(
        self, subject: AuthorizationSubject, approval_id: UUID, round: int
    ) -> TaskAgentApprovalReview:
        if subject.actor_type is not ActorType.HUMAN:
            raise AuthorizationDenied("Approval review requires its assigned human")
        if type(round) is not int or not 1 <= round <= 6:
            raise InvalidMutation("Approval review round is outside its bound")
        async with self.sessions() as session:
            approval = await session.scalar(
                select(Approval).where(
                    Approval.tenant_id == subject.tenant_id, Approval.id == approval_id
                )
            )
            row = await session.scalar(
                select(ApprovalRound).where(
                    ApprovalRound.tenant_id == subject.tenant_id,
                    ApprovalRound.approval_id == approval_id,
                    ApprovalRound.round == round,
                )
            )
            if approval is None or row is None or row.approver_principal_id != subject.principal_id:
                raise ResourceNotFound("Approval subject not found")
            task = await session.scalar(
                select(Task).where(Task.tenant_id == subject.tenant_id, Task.id == approval.task_id)
            )
            if task is None or approval.approval_type != "agent_plan":
                raise ResourceNotFound("Agent approval subject not found")
            scope = ResourceScope(task.tenant_id, task.organization_id, task.workspace_id)
            targets = [
                (
                    Action.APPROVAL_READ,
                    "approval",
                    approval_id,
                    scope,
                    ResourceAttributes(task.owner_principal_id),
                ),
                (
                    Action.TASK_READ,
                    "task",
                    task.id,
                    scope,
                    ResourceAttributes(task.owner_principal_id),
                ),
                (
                    Action.EMPLOYEE_RELEASE_READ,
                    "employee_release",
                    task.employee_release_id,
                    scope,
                    ResourceAttributes(),
                ),
            ]
            for target in targets:
                await self._require(subject, *target)
            document, reference = await load_approval_document(
                session, task, uuid5(approval_id, f"round:{round}")
            )
            frame = agent_approval_workflow_input(document, reference)
            if (
                frame.approval_id,
                frame.round,
                frame.subject_digest,
                frame.risk_level,
                frame.input_revision_id,
                frame.target_action,
                frame.approver_principal_id,
                frame.escalation_principal_id,
                frame.deadline_at,
                frame.child_workflow_id,
            ) != (
                approval_id,
                round,
                row.subject_digest,
                row.risk_level,
                row.input_revision_id,
                row.target_action,
                row.approver_principal_id,
                row.escalation_principal_id,
                row.deadline_at,
                row.child_workflow_id,
            ) or not row.child_run_id:
                raise InvalidMutation("Recorded approval subject differs from its round")
            manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
            if payload_checksum(manifest.model_dump(mode="json")) != task.input_digest or (
                frame.execution_principal_id,
                frame.approver_principal_id,
                frame.escalation_principal_id,
            ) != (
                *approval_assignment(manifest, escalated=reference.escalation_origin is not None),
            ):
                raise InvalidMutation("Recorded approval assignment differs from its Task")
            release = await session.scalar(
                select(EmployeeRelease).where(
                    EmployeeRelease.tenant_id == task.tenant_id,
                    EmployeeRelease.id == task.employee_release_id,
                )
            )
            if (
                release is None
                or (release.source_kind, release.release_version, release.checksum)
                != ("assembly", document.subject.release.version, document.subject.release.checksum)
                or payload_checksum(release.snapshot) != release.checksum
            ):
                raise InvalidMutation("Recorded approval release is unavailable")
            body = AssembledReleaseSnapshot.model_validate(release.snapshot)
            nodes = {node.descriptor.reference: node for node in body.dependency_manifest.nodes}
            closure = {}
            pending = [step.capability for step in document.subject.steps]
            while pending:
                ref = pending.pop()
                if ref in closure:
                    continue
                if ref not in nodes:
                    raise InvalidMutation("Recorded capability is outside its release")
                closure[ref] = nodes[ref]
                pending.extend(d.reference for d in nodes[ref].dependencies)
            labels = {}
            for node in closure.values():
                ref = node.descriptor.reference
                if ref.kind not in {"skill", "tool", "workflow", "connector"}:
                    continue
                obj = await self.registry.get_object(subject, AssetKind(ref.kind), ref.object_id)
                version = await self.registry.get_version(
                    subject, AssetKind(ref.kind), ref.object_id, ref.version
                )
                if version.descriptor().to_payload() != node.descriptor.model_dump(mode="json"):
                    raise InvalidMutation("Recorded approval capability version differs")
                labels[ref] = (version.definition.name, obj.status)
                action = {
                    "skill": Action.SKILL_READ,
                    "tool": Action.TOOL_READ,
                    "workflow": Action.WORKFLOW_DEFINITION_READ,
                    "connector": Action.CONNECTOR_READ,
                }[ref.kind]
                targets.append(
                    (
                        action,
                        ref.kind,
                        obj.id,
                        ResourceScope(obj.tenant_id, obj.organization_id, obj.workspace_id),
                        ResourceAttributes(obj.owner_principal_id, obj.status),
                    )
                )
            capabilities = []
            for step in document.subject.steps:
                if step.capability not in labels:
                    raise InvalidMutation("Recorded approval capability is not pinned")
                name, _ = labels[step.capability]
                dependencies = [step.capability]
                seen = set()
                status: Literal["active", "disabled"] = "active"
                while dependencies:
                    dependency = dependencies.pop()
                    if dependency in seen:
                        continue
                    seen.add(dependency)
                    if dependency in labels and labels[dependency][1] != "active":
                        status = "disabled"
                    dependencies.extend(d.reference for d in closure[dependency].dependencies)
                capabilities.append(
                    ApprovalReviewCapability(
                        step_key=step.step_key,
                        name=name,
                        status=status,
                    )
                )
            sources = []
            for source_ref in document.subject.sources:
                artifact = await session.scalar(
                    select(Artifact).where(
                        Artifact.tenant_id == task.tenant_id, Artifact.id == source_ref.artifact_id
                    )
                )
                artifact_version = await session.scalar(
                    select(ArtifactVersion).where(
                        ArtifactVersion.tenant_id == task.tenant_id,
                        ArtifactVersion.artifact_id == source_ref.artifact_id,
                        ArtifactVersion.version == source_ref.artifact_version,
                    )
                )
                if (
                    artifact is None
                    or artifact_version is None
                    or artifact_version.scan_status not in {"not_scanned", "clean"}
                    or artifact.workspace_id != task.workspace_id
                    or (
                        artifact.status,
                        artifact_version.checksum,
                        artifact_version.storage_status,
                    )
                    != ("active", source_ref.checksum, "available")
                ):
                    raise AuthorizationDenied("Approval source is unavailable in the current scope")
                for action in (Action.ARTIFACT_READ, Action.ARTIFACT_DOWNLOAD):
                    target = (
                        action,
                        "artifact",
                        artifact.id,
                        scope,
                        ResourceAttributes(status=artifact.status),
                    )
                    await self._require(subject, *target)
                    targets.append(target)
                sources.append(
                    ApprovalReviewSource(
                        reference=source_ref,
                        title=artifact.title,
                        size_bytes=artifact_version.size_bytes,
                        media_type=artifact_version.media_type,
                    )
                )
            candidate = document.request.decision.cognition.decision
            assert candidate is not None
            evidence = await session.get(Evidence, candidate.evidence_id)
            if evidence is None or (
                evidence.tenant_id,
                evidence.organization_id,
                evidence.workspace_id,
                evidence.source_kind,
                evidence.source,
                evidence.checksum,
                evidence.verification_status,
            ) != (
                task.tenant_id,
                task.organization_id,
                task.workspace_id,
                KIND,
                SOURCE,
                candidate.evidence_checksum,
                "verified",
            ):
                raise AuthorizationDenied("Approval decision evidence is unavailable")
            metadata = AgentDecisionEvidenceDocument.model_validate(evidence.verification_details)
            if (
                _reference(evidence.id, metadata) != candidate
                or payload_checksum(evidence.verification_details) != evidence.checksum
            ):
                raise InvalidMutation("Recorded decision evidence differs")
            evidence_target = (
                Action.EVIDENCE_READ,
                "evidence",
                evidence.id,
                scope,
                ResourceAttributes(evidence.actor_id),
            )
            await self._require(subject, *evidence_target)
            targets.append(evidence_target)
            revision = await _latest_revision(session, task)
            current = (frame.input_digest, frame.input_revision_id) == (
                (revision.input_digest, revision.id)
                if revision is not None
                else (task.input_digest, None)
            )
            again, again_ref = await load_approval_document(session, task, reference.operation_id)
            if (again, again_ref) != (document, reference):
                raise InvalidMutation("Recorded approval changed during review")
            # Registry reads may suspend: refresh every dependency and permission before disclosure.
            for node in closure.values():
                ref = node.descriptor.reference
                if ref in labels:
                    obj = await self.registry.get_object(
                        subject, AssetKind(ref.kind), ref.object_id
                    )
                    version = await self.registry.get_version(
                        subject, AssetKind(ref.kind), ref.object_id, ref.version
                    )
                    if (version.definition.name, obj.status) != labels[
                        ref
                    ] or version.descriptor().to_payload() != node.descriptor.model_dump(
                        mode="json"
                    ):
                        raise InvalidMutation("Approval capability changed during review")
            for target in targets:
                await self._require(subject, *target)
            return TaskAgentApprovalReview(
                approval_id=approval_id,
                task_id=task.id,
                round=round,
                subject_digest=reference.subject_checksum,
                document_checksum=reference.document_checksum,
                prepared_at=document.prepared_at,
                input_status="current" if current else "superseded",
                current_task_risk_level=cast(Risk, task.risk_level),
                subject=document.subject,
                parameters=document.parameters,
                sources=tuple(sources),
                capabilities=tuple(capabilities),
            )
