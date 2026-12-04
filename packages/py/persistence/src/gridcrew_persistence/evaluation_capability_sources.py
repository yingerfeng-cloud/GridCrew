"""Enumerate closed-Task capability facts with current read rights, without live authority.

Output byte/semantic verification and independent service journals are separate gates.
Persistent registration, admission and dispatch authorization never imply successful I/O.
"""

import asyncio
import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Literal, TypeVar, cast
from uuid import UUID, uuid5

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.evaluation_decision_sources import EvaluationDecisionSourceReader
from gridcrew_application.model_call_queries import TaskReadAuthority
from gridcrew_application.policy import Action
from gridcrew_application.registry import RegistryService
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.capability_results import (
    CAPABILITY_RESULT_KIND,
    CAPABILITY_RESULT_SOURCE,
    CapabilityResultDocument,
)
from gridcrew_contracts.document_publications import (
    DocumentPublicationIntent,
    publication_checksum,
)
from gridcrew_contracts.document_tool_dispatches import DocumentToolDispatchDocument
from gridcrew_contracts.document_transport import DocumentTransportDocument
from gridcrew_contracts.evaluation_capabilities import (
    EvaluationCaseCapabilitySources,
    HistoricalCapabilityActivity,
    HistoricalCapabilityAttempt,
    HistoricalCapabilityRegistration,
    HistoricalCapabilityResult,
    HistoricalToolDispatch,
)
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    NativePublicationPreviewFact,
    NativeStepFact,
)
from gridcrew_contracts.file_inspection_v2 import FILE_TOOL_BINDING_V2
from gridcrew_contracts.file_inspection_v3 import FILE_TOOL_BINDING_V3
from gridcrew_contracts.file_tool_authorizations import FILE_TOOL_AUTHORIZATION_KIND
from gridcrew_contracts.file_tool_dispatches import FileToolDispatchDocument
from gridcrew_contracts.file_tool_dispatches_v2 import FileToolDispatchDocumentV2
from gridcrew_contracts.file_tool_dispatches_v3 import FileToolDispatchDocumentV3
from gridcrew_contracts.publication_authorizations import (
    PUBLICATION_AUTHORIZATION_KIND,
    HistoricalPublicationAuthorization,
)
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentNestedToolRequest,
    TaskAgentReceipt,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalPreviewReference
from gridcrew_contracts.task_publication_dispatches import (
    PUBLICATION_OPERATION,
    PUBLICATION_SEND_OPERATION,
    TaskPublicationSendDocument,
)
from gridcrew_contracts.task_publication_previews import (
    PREVIEW_EVIDENCE_KIND,
    PREVIEW_EVIDENCE_SOURCE,
    PREVIEW_OPERATION,
    TaskPublicationPreviewDispatch,
    TaskPublicationPreviewEvidence,
    TaskPublicationPreviewRequest,
)
from gridcrew_contracts.task_publication_results import (
    PUBLICATION_RESULT_KIND,
    PUBLICATION_RESULT_SOURCE,
    TaskPublicationResultDocument,
)
from gridcrew_domain.assembly import AssetKind, payload_checksum
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.document_tool_dispatch_models import DocumentToolDispatchRecord
from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from gridcrew_persistence.evaluation_case_materialization import CaseSourceMaterialization
from gridcrew_persistence.evaluation_model_sources import _EvidenceReads, _value
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.historical_file_tool_authorizations import (
    historical_file_tool_authorization,
)
from gridcrew_persistence.historical_publication_authorizations import (
    historical_publication_authorization,
)
from gridcrew_persistence.historical_tool_authorizations import (
    historical_document_tool_authorization,
)
from gridcrew_persistence.model_observation_documents import ModelSourceBlobs
from gridcrew_persistence.models import ActivityOperation, ArtifactEvidenceLink, Base, Evidence
from gridcrew_persistence.publication_facts import PublicationFacts
from gridcrew_persistence.selected_permissions import require_current_actions
from gridcrew_persistence.task_publication_previews import SqlTaskPublicationPreviews
from gridcrew_persistence.tool_authorizations import KIND as TOOL_AUTHORIZATION_KIND
from gridcrew_persistence.tool_authorizations import tool_authorization_identity

T = TypeVar("T", bound=Base)
_KINDS = (
    "skill_run",
    "tool_call",
    PREVIEW_OPERATION,
    PUBLICATION_OPERATION,
    PUBLICATION_SEND_OPERATION,
)


@dataclass(frozen=True)
class _Rows:
    skills: tuple[SkillRun, ...]
    tools: tuple[ToolCall, ...]
    skill_attempts: tuple[SkillAttempt, ...]
    tool_attempts: tuple[ToolCallAttempt, ...]
    skill_results: tuple[SkillRunResult, ...]
    tool_results: tuple[ToolCallResult, ...]
    files: tuple[FileToolDispatchRecord, ...]
    documents: tuple[DocumentToolDispatchRecord, ...]
    transports: tuple[DocumentTransportRecord, ...]
    operations: tuple[ActivityOperation, ...]
    authorizations: tuple[Evidence, ...] = ()

    def stamp(self) -> str:
        return payload_checksum(
            [
                [
                    {k: _value(getattr(row, k)) for k in row.__mapper__.column_attrs.keys()}
                    for row in group
                ]
                for group in (
                    self.skills,
                    self.tools,
                    self.skill_attempts,
                    self.tool_attempts,
                    self.skill_results,
                    self.tool_results,
                    self.files,
                    self.documents,
                    self.transports,
                    self.operations,
                    self.authorizations,
                )
            ]
        )


async def _rows(session: AsyncSession, tenant: UUID, task: UUID) -> _Rows:
    async def take(model: type[T], bound: int) -> tuple[T, ...]:
        table = model.__table__
        query = select(model).where(table.c.tenant_id == tenant, table.c.task_id == task)
        if model is ActivityOperation:
            query = query.where(table.c.operation_type.in_(_KINDS))
        rows = tuple(
            await session.scalars(
                query.order_by(*table.primary_key)
                .limit(bound + 1)
                .execution_options(populate_existing=True)
            )
        )
        if len(rows) > bound:
            raise InvalidMutation("Historical capability collection exceeds its diagnostic bound")
        if any(r.tenant_id != tenant or r.task_id != task for r in rows):  # type: ignore[attr-defined]
            raise InvalidMutation("Historical capability rows belong to another Task scope")
        return rows

    documents = await take(DocumentToolDispatchRecord, 192)
    files = await take(FileToolDispatchRecord, 192)
    operations = await take(ActivityOperation, 512)
    authorization_ids = [tool_authorization_identity(row.id) for row in documents]
    authorization_ids.extend(tool_authorization_identity(row.id) for row in files)
    authorization_ids.extend(
        tool_authorization_identity(row.operation_id)
        for row in operations
        if row.operation_type == PUBLICATION_SEND_OPERATION
        or (row.operation_type == PREVIEW_OPERATION and row.attempt_count > 0)
    )
    # Include orphans for this Task and any wrong-kind/wrong-scope row occupying an
    # expected sidecar identity. A successful-result filter would hide failed sends.
    authorizations = tuple(
        await session.scalars(
            select(Evidence)
            .where(
                Evidence.tenant_id == tenant,
                or_(
                    Evidence.source_kind.in_(
                        (
                            TOOL_AUTHORIZATION_KIND,
                            FILE_TOOL_AUTHORIZATION_KIND,
                            PUBLICATION_AUTHORIZATION_KIND,
                        )
                    )
                    & (Evidence.verification_details["task_id"].as_string() == str(task)),
                    Evidence.id.in_(authorization_ids),
                ),
            )
            .order_by(Evidence.id)
            .limit(641)
            .execution_options(populate_existing=True)
        )
    )
    if len(authorizations) > 640 or any(r.tenant_id != tenant for r in authorizations):
        raise InvalidMutation("Tool authorization inventory exceeds its Task scope or bound")
    if any(r.id not in authorization_ids for r in authorizations):
        raise InvalidMutation(
            "Tool authorization has no original file or document dispatch or publication send"
        )
    return _Rows(
        await take(SkillRun, 64),
        await take(ToolCall, 64),
        await take(SkillAttempt, 192),
        await take(ToolCallAttempt, 192),
        await take(SkillRunResult, 192),
        await take(ToolCallResult, 192),
        files,
        documents,
        await take(DocumentTransportRecord, 192),
        operations,
        authorizations,
    )


class SqlEvaluationCapabilitySources:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        decisions: EvaluationDecisionSourceReader,
        authorization: AuthorizationService,
        registry: RegistryService,
        artifacts: ArtifactService,
        tasks: TaskReadAuthority,
        *,
        authorization_blobs: ModelSourceBlobs | None = None,
        environment: str = "test",
        materialization: CaseSourceMaterialization | None = None,
    ) -> None:
        self._materialization = materialization
        self._sessions, self._decisions = sessions, decisions
        self._authorization, self._registry, self._artifacts = authorization, registry, artifacts
        self._tasks = tasks
        if environment not in {"local", "test", "development", "staging", "production"}:
            raise ValueError("Tool authorization reads require an explicit storage environment")
        self._authorization_blobs, self._environment = authorization_blobs, environment

    @staticmethod
    def _native(
        source: EvaluationCaseNativeSources,
        native: TaskAgentNativeAttempt,
        request: TaskAgentStepRequest | TaskPublicationPreviewRequest,
    ) -> None:
        match = [
            (run, a)
            for run in source.runs
            for a in run.activities
            if run.target.run_id == native.binding.run_id and a.activity_id == native.activity_id
        ]
        if len(match) != 1:
            raise InvalidMutation("Capability attempt has no exact native Activity")
        run, activity = match[0]
        t, b = run.target, native.binding
        c = (
            request.opening.decision.inputs.context
            if isinstance(request, TaskPublicationPreviewRequest)
            else request.decision.inputs.context
        )
        if (
            (
                c.scope.tenant_id,
                c.owner_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                c.actor_principal_id,
                c.run_generation,
                c.release.checksum,
            )
            != (
                t.tenant_id,
                t.task_id,
                t.organization_id,
                t.workspace_id,
                t.execution_principal_id,
                t.run_generation,
                t.release_checksum,
            )
            or (b.namespace, b.workflow_id, b.run_id, b.run_generation, b.workflow_build_id)
            != (t.namespace, t.workflow_id, t.run_id, t.run_generation, t.workflow_build_id)
            or b.workflow_type != "DigitalEmployeeTaskWorkflow"
            or b.workflow_task_queue != "gridcrew.execution.workflow.v1"
        ):
            raise InvalidMutation("Capability native binding differs from the original Run")
        fact = activity.fact
        expected = (
            request.checksum
            if isinstance(request, TaskPublicationPreviewRequest)
            else task_step_request_checksum(request)
        )
        if (
            native.request_checksum != expected
            or activity.last_started_attempt is None
            or native.attempt > activity.last_started_attempt
            or activity.task_queue != "gridcrew.execution.tool.v1"
            or not isinstance(fact, (NativeStepFact, NativePublicationPreviewFact))
            or fact.request != request
        ):
            raise InvalidMutation("Capability native attempt differs from its observed request")

    @staticmethod
    def _request(
        root: SkillRun | ToolCall, operation: ActivityOperation
    ) -> tuple[
        TaskAgentStepRequest | TaskAgentNestedToolRequest | TaskPublicationPreviewRequest,
        AssetVersionContract,
        UUID,
        str,
    ]:
        if operation.operation_type == PREVIEW_OPERATION:
            preview = TaskPublicationPreviewRequest.model_validate(root.snapshot)
            return preview, preview.requirement.capability, preview.operation_id, preview.checksum
        if isinstance(root, ToolCall) and root.parent_skill_run_id is not None:
            nested = TaskAgentNestedToolRequest.model_validate(root.snapshot)
            return (
                nested,
                nested.tool,
                nested_tool_operation_id(nested),
                nested_tool_request_hash(nested),
            )
        request = TaskAgentStepRequest.model_validate(root.snapshot)
        return (
            request,
            request.step.capability,
            capability_operation_id(request),
            capability_request_hash(request),
        )

    async def _registration(
        self,
        subject: AuthorizationSubject,
        source: EvaluationCaseNativeSources,
        decisions: EvaluationCaseDecisionSources,
        rows: _Rows,
        root: SkillRun | ToolCall,
        targets: list[tuple[AuthorizationRequest, ResourceAttributes]],
    ) -> HistoricalCapabilityRegistration:
        operations = [o for o in rows.operations if o.operation_id == root.operation_id]
        if len(operations) != 1:
            raise InvalidMutation("Capability registration has no original operation")
        op = operations[0]
        frame, ref, operation_id, digest = self._request(root, op)
        parent = frame.parent if isinstance(frame, TaskAgentNestedToolRequest) else frame
        decision = (
            parent.opening.decision
            if isinstance(parent, TaskPublicationPreviewRequest)
            else parent.decision
        )
        c = decision.inputs.context
        candidate = decision.cognition.decision
        if candidate is None:
            raise InvalidMutation("Capability has no original checked decision")
        known = {d.reference.evidence_id: d.reference for d in decisions.decisions}
        invocation = decision.cognition.invocation
        model = next((m for m in decisions.models.calls if m.call_id == invocation.call_id), None)
        if (
            known.get(candidate.evidence_id) != candidate
            or ref.kind != ("skill" if isinstance(root, SkillRun) else "tool")
            or model is None
            or model.inputs != decision.inputs
            or model.request_hash != invocation.request_hash
            or candidate.result != "checked_candidate"
            or (
                root.id,
                root.operation_id,
                root.task_id,
                root.release_id,
                root.organization_id,
                root.workspace_id,
                root.decision_evidence_id,
                root.capability_id,
                root.capability_version,
                root.request_hash,
                root.created_by,
            )
            != (
                uuid5(operation_id, "registration"),
                operation_id,
                source.task_id,
                c.release.object_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                candidate.evidence_id,
                ref.object_id,
                ref.version,
                digest,
                c.actor_principal_id,
            )
            or (c.scope.tenant_id, c.owner_id, c.purpose)
            != (subject.tenant_id, source.task_id, "evaluation")
            or (op.task_id, op.target_type, op.target_id, op.request_hash)
            != (source.task_id, ref.kind, ref.object_id, digest)
            or root.created_at > datetime.now(UTC)
        ):
            raise InvalidMutation(
                "Capability registration differs from its original decision and scope"
            )
        obj = await self._registry.get_object(subject, AssetKind(ref.kind), ref.object_id)
        targets.append(
            (
                AuthorizationRequest(
                    Action.SKILL_READ.value if ref.kind == "skill" else Action.TOOL_READ.value,
                    ref.kind,
                    ref.object_id,
                    ResourceScope(obj.tenant_id, obj.organization_id, obj.workspace_id),
                ),
                ResourceAttributes(obj.owner_principal_id, obj.status),
            )
        )
        await require_current_actions(
            self._authorization,
            subject,
            (
                (
                    AuthorizationRequest(
                        Action.SKILL_READ.value if ref.kind == "skill" else Action.TOOL_READ.value,
                        ref.kind,
                        ref.object_id,
                        ResourceScope(obj.tenant_id, obj.organization_id, obj.workspace_id),
                    ),
                    ResourceAttributes(obj.owner_principal_id, obj.status),
                ),
            ),
        )
        version = await self._registry.get_version(
            subject, AssetKind(ref.kind), ref.object_id, ref.version
        )
        if version.reference.to_payload() != ref.model_dump(mode="json"):
            raise InvalidMutation("Historical capability version changed")
        descriptor = version.descriptor()
        if not all(
            (
                descriptor.implementation_digest,
                descriptor.input_schema_checksum,
                descriptor.output_schema_checksum,
            )
        ):
            raise InvalidMutation("Historical capability has no pinned implementation/schema")
        assert descriptor.implementation_digest is not None
        assert descriptor.input_schema_checksum is not None
        assert descriptor.output_schema_checksum is not None
        # Disabled objects remain readable historical sources, never execution eligibility.
        if obj.tenant_id != subject.tenant_id:
            raise InvalidMutation("Historical capability object belongs to another tenant")
        attempts = rows.skill_attempts if isinstance(root, SkillRun) else rows.tool_attempts
        admitted = [a for a in attempts if a.registration_id == root.id]
        if [a.number for a in sorted(admitted, key=lambda a: a.number)] != list(
            range(1, len(admitted) + 1)
        ) or len(admitted) > 3:
            raise InvalidMutation("Historical capability attempts are incomplete")
        ordinary = op.operation_type in {"skill_run", "tool_call"}
        if ordinary and (
            op.operation_type != ("skill_run" if isinstance(root, SkillRun) else "tool_call")
            or op.attempt_count != len(admitted)
        ):
            raise InvalidMutation("Capability operation admission count differs")
        result = []
        for a in sorted(admitted, key=lambda a: a.number):
            native = TaskAgentNativeAttempt.model_validate(a.snapshot)
            checksum = payload_checksum(native.model_dump(mode="json"))
            b = native.binding
            if (
                a.id,
                a.checksum,
                a.task_id,
                a.namespace,
                a.workflow_id,
                a.native_run_id,
                a.run_generation,
                a.native_activity_id,
                a.native_attempt,
                a.admitted_by,
            ) != (
                uuid5(root.id, checksum),
                checksum,
                source.task_id,
                b.namespace,
                b.workflow_id,
                b.run_id,
                b.run_generation,
                native.activity_id,
                native.attempt,
                c.actor_principal_id,
            ) or not root.created_at <= a.admitted_at <= datetime.now(UTC):
                raise InvalidMutation(
                    "Historical capability admission differs from its original native fact"
                )
            self._native(source, native, parent)
            parent_id = a.parent_skill_attempt_id if isinstance(a, ToolCallAttempt) else None
            if isinstance(frame, TaskAgentNestedToolRequest):
                if not isinstance(root, ToolCall):
                    raise InvalidMutation("A nested registration must be a Tool")
                expected_parent = uuid5(capability_operation_id(frame.parent), "registration")
                parent_attempt = next((p for p in rows.skill_attempts if p.id == parent_id), None)
                if (
                    root.parent_skill_run_id != expected_parent
                    or parent_attempt is None
                    or parent_attempt.registration_id != expected_parent
                    or parent_attempt.snapshot != a.snapshot
                    or root.native_request_hash != native.request_checksum
                ):
                    raise InvalidMutation("Nested Tool admission lost its actual Skill parent")
            elif parent_id is not None:
                raise InvalidMutation("Direct Tool admission cannot claim a Skill parent")
            result.append(
                HistoricalCapabilityAttempt(
                    attempt_id=a.id,
                    number=a.number,
                    native=native,
                    admitted_at=a.admitted_at,
                    parent_skill_attempt_id=parent_id,
                )
            )
        if not ordinary and admitted:
            raise InvalidMutation("Publication sends cannot also consume legacy Tool admissions")
        kind: Literal["skill_run", "tool_call", "publication_preview", "publication"] = (
            "skill_run"
            if isinstance(root, SkillRun)
            else (
                "publication_preview"
                if op.operation_type == PREVIEW_OPERATION
                else "publication"
                if op.operation_type == PUBLICATION_OPERATION
                else "tool_call"
            )
        )
        return HistoricalCapabilityRegistration(
            registration_id=root.id,
            operation_id=operation_id,
            kind=kind,
            request_checksum=digest,
            capability=ref,
            implementation_digest=descriptor.implementation_digest,
            input_schema_checksum=descriptor.input_schema_checksum,
            output_schema_checksum=descriptor.output_schema_checksum,
            decision_evidence_id=candidate.evidence_id,
            step_key=parent.requirement.step_key
            if isinstance(parent, TaskPublicationPreviewRequest)
            else parent.step.step_key,
            input_revision=c.input_revision,
            parent_skill_run_id=root.parent_skill_run_id if isinstance(root, ToolCall) else None,
            created_at=root.created_at,
            attempts=tuple(result),
            results=(),
            result_verification="publication_graph_pending"
            if kind == "publication"
            else "metadata_only",
        )

    async def _result(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        reads: _EvidenceReads,
        row: SkillRunResult | ToolCallResult,
        registration: HistoricalCapabilityRegistration,
        scope: ResourceScope,
        targets: list[tuple[AuthorizationRequest, ResourceAttributes]],
    ) -> HistoricalCapabilityResult:
        doc = CapabilityResultDocument.model_validate(row.body)
        attempt = next((a for a in registration.attempts if a.attempt_id == row.attempt_id), None)
        digest = payload_checksum(doc.model_dump(mode="json"))
        if (
            attempt is None
            or doc.kind != ("skill_run" if isinstance(row, SkillRunResult) else "tool_call")
            or doc.kind != registration.kind
            or (doc.implementation_digest, doc.output_schema_checksum)
            != (registration.implementation_digest, registration.output_schema_checksum)
            or (
                row.id,
                row.checksum,
                row.registration_id,
                row.task_id,
                row.output_artifact_id,
                row.output_artifact_version,
                row.output_checksum,
                row.evidence_id,
                row.link_id,
                row.created_by,
                row.created_at,
            )
            != (
                uuid5(row.attempt_id, "result"),
                digest,
                registration.registration_id,
                doc.task_id,
                doc.output.artifact_id,
                doc.output.artifact_version,
                doc.output.checksum,
                uuid5(row.id, "evidence"),
                uuid5(row.id, "link"),
                doc.collector_principal_id,
                doc.recorded_at,
            )
            or (
                doc.registration_id,
                doc.attempt_id,
                doc.capability,
                doc.request_checksum,
                doc.native_attempt,
            )
            != (
                registration.registration_id,
                row.attempt_id,
                registration.capability,
                registration.request_checksum,
                attempt.native,
            )
            or doc.actor_principal_id == doc.collector_principal_id
            or not attempt.admitted_at <= doc.recorded_at <= datetime.now(UTC)
        ):
            raise InvalidMutation("Historical capability result differs from its admission")
        evidence = await reads.get_evidence(subject, row.evidence_id)
        if (evidence.tenant_id, evidence.organization_id, evidence.workspace_id) != (
            scope.tenant_id,
            scope.organization_id,
            scope.workspace_id,
        ):
            raise InvalidMutation("Historical result Evidence belongs to another Task scope")
        if (
            evidence.source_kind,
            evidence.source,
            evidence.request_id,
            evidence.service_or_model_version,
            evidence.verification_status,
            evidence.schema_version,
            evidence.checksum,
            evidence.verification_details,
            evidence.actor_id,
            evidence.data_time,
        ) != (
            CAPABILITY_RESULT_KIND,
            CAPABILITY_RESULT_SOURCE,
            str(row.id),
            doc.implementation_digest,
            "verified",
            1,
            digest,
            doc.model_dump(mode="json"),
            doc.collector_principal_id,
            doc.recorded_at,
        ):
            raise InvalidMutation("Historical capability result Evidence changed")
        links = tuple(
            await session.scalars(
                select(ArtifactEvidenceLink)
                .where(
                    ArtifactEvidenceLink.tenant_id == subject.tenant_id,
                    ArtifactEvidenceLink.id == row.link_id,
                )
                .execution_options(populate_existing=True)
            )
        )
        if len(links) != 1 or (
            links[0].artifact_id,
            links[0].artifact_version,
            links[0].evidence_id,
            links[0].status,
        ) != (doc.output.artifact_id, doc.output.artifact_version, row.evidence_id, "active"):
            raise InvalidMutation("Historical capability Artifact/Evidence association differs")
        artifact = await self._artifacts.get_artifact(subject, doc.output.artifact_id)
        targets.extend(
            (
                (
                    AuthorizationRequest(
                        Action.EVIDENCE_READ.value, "evidence", row.evidence_id, scope
                    ),
                    ResourceAttributes(status="active"),
                ),
                (
                    AuthorizationRequest(
                        Action.ARTIFACT_READ.value, "artifact", artifact.id, scope
                    ),
                    ResourceAttributes(status=artifact.status),
                ),
            )
        )
        versions = await self._artifacts.list_versions(subject, doc.output.artifact_id)
        version = next((v for v in versions if v.version == doc.output.artifact_version), None)
        if (
            (artifact.tenant_id, artifact.organization_id, artifact.workspace_id)
            != (scope.tenant_id, scope.organization_id, scope.workspace_id)
            or artifact.status != "active"
            or version is None
            or version.checksum != doc.output.checksum
            or version.scan_status not in {"not_scanned", "clean"}
            or version.storage_status != "available"
        ):
            raise InvalidMutation("Historical output Artifact metadata is unavailable")
        return HistoricalCapabilityResult(
            result_id=row.id,
            attempt_id=row.attempt_id,
            checksum=digest,
            output=doc.output,
            evidence_id=row.evidence_id,
            child_result_ids=doc.child_result_ids,
            recorded_at=doc.recorded_at,
        )

    async def _dispatches(
        self,
        source: EvaluationCaseNativeSources,
        rows: _Rows,
        registrations: dict[UUID, HistoricalCapabilityRegistration],
        reads: _EvidenceReads,
        subject: AuthorizationSubject,
    ) -> list[HistoricalToolDispatch]:
        results = []
        attempts = {a.attempt_id: (r, a) for r in registrations.values() for a in r.attempts}
        for row in cast(
            tuple[FileToolDispatchRecord | DocumentToolDispatchRecord, ...],
            (*rows.files, *rows.documents),
        ):
            pair = attempts.get(row.attempt_id)
            if pair is None:
                raise InvalidMutation("Tool dispatch has no original admission")
            registration, attempt = pair
            doc = (
                (
                    FileToolDispatchDocumentV3
                    if row.body.get("binding_id") == FILE_TOOL_BINDING_V3
                    else FileToolDispatchDocumentV2
                    if row.body.get("binding_id") == FILE_TOOL_BINDING_V2
                    else FileToolDispatchDocument
                ).model_validate(row.body)
                if isinstance(row, FileToolDispatchRecord)
                else DocumentToolDispatchDocument.model_validate(row.body)
            )
            digest = payload_checksum(doc.model_dump(mode="json"))
            if (
                (
                    row.id,
                    row.registration_id,
                    row.task_id,
                    row.checksum,
                    row.created_at,
                    row.created_by,
                )
                != (
                    uuid5(row.attempt_id, "dispatch"),
                    registration.registration_id,
                    source.task_id,
                    digest,
                    doc.dispatched_at,
                    doc.actor_principal_id,
                )
                or (
                    doc.registration_id,
                    doc.attempt_id,
                    doc.capability,
                    doc.request_checksum,
                    doc.native_attempt,
                )
                != (
                    registration.registration_id,
                    row.attempt_id,
                    registration.capability,
                    registration.request_checksum,
                    attempt.native,
                )
                or doc.parameter_checksum
                != payload_checksum(doc.parameters.model_dump(mode="json"))
                or (doc.implementation_digest, doc.output_schema_checksum)
                != (registration.implementation_digest, registration.output_schema_checksum)
                or not attempt.admitted_at <= doc.dispatched_at <= datetime.now(UTC)
            ):
                raise InvalidMutation("Historical Tool dispatch differs from its actual admission")
            transports = [r for r in rows.transports if r.attempt_id == row.attempt_id]
            checksum = None
            size = None
            if transports:
                if not isinstance(row, DocumentToolDispatchRecord) or len(transports) != 1:
                    raise InvalidMutation("Historical document transport has an invalid dispatch")
                transport = transports[0]
                proof = DocumentTransportDocument.model_validate(transport.body)
                captured = next(
                    (r for r in registration.results if r.attempt_id == row.attempt_id), None
                )
                if (
                    captured is None
                    or transport.checksum != payload_checksum(proof.model_dump(mode="json"))
                    or (
                        transport.id,
                        transport.result_id,
                        transport.dispatch_id,
                        transport.registration_id,
                        transport.task_id,
                        transport.evidence_id,
                        transport.raw_artifact_id,
                        transport.raw_artifact_version,
                        transport.raw_checksum,
                        transport.raw_link_id,
                        transport.created_by,
                        transport.created_at,
                    )
                    != (
                        uuid5(row.attempt_id, "document-transport"),
                        proof.result_id,
                        proof.dispatch_id,
                        proof.registration_id,
                        proof.task_id,
                        proof.evidence_id,
                        proof.raw.artifact_id,
                        proof.raw.artifact_version,
                        proof.raw.checksum,
                        proof.raw_link_id,
                        proof.collector_principal_id,
                        proof.observed_at,
                    )
                    or proof.dispatch_checksum != digest
                    or proof.dispatch_id != row.id
                    or proof.task_id != source.task_id
                    or proof.attempt_id != row.attempt_id
                    or proof.registration_id != registration.registration_id
                    or captured.result_id != proof.result_id
                    or captured.evidence_id != proof.evidence_id
                    or captured.output.checksum != proof.output_checksum
                    or proof.collector_principal_id == doc.actor_principal_id
                    or not doc.dispatched_at <= proof.observed_at <= captured.recorded_at
                ):
                    raise InvalidMutation("Document transport metadata differs from its dispatch")
                checksum, size = proof.raw.checksum, proof.raw_size_bytes
            authorization = None
            sidecar = next(
                (r for r in rows.authorizations if r.id == tool_authorization_identity(row.id)),
                None,
            )
            if sidecar is not None:
                if self._authorization_blobs is None:
                    raise InvalidMutation("Tool authorization private source reader is unavailable")
                root = next(r for r in rows.tools if r.id == row.registration_id)
                operation = next(r for r in rows.operations if r.operation_id == root.operation_id)
                request = self._request(root, operation)[0]
                if isinstance(request, TaskPublicationPreviewRequest):
                    raise InvalidMutation("Tool authorization cannot belong to a preview")
                if isinstance(doc, DocumentToolDispatchDocument):
                    authorization = await historical_document_tool_authorization(
                        reads,
                        subject,
                        self._authorization_blobs,
                        request,
                        doc,
                        sidecar,
                        self._environment,
                    )
                else:
                    authorization = await historical_file_tool_authorization(
                        reads,
                        subject,
                        self._authorization_blobs,
                        request,
                        doc,
                        sidecar,
                        self._environment,
                    )
            results.append(
                HistoricalToolDispatch(
                    dispatch_id=row.id,
                    registration_id=registration.registration_id,
                    kind=(
                        "file_v3"
                        if type(doc) is FileToolDispatchDocumentV3
                        else "file_v2"
                        if type(doc) is FileToolDispatchDocumentV2
                        else "file"
                        if isinstance(row, FileToolDispatchRecord)
                        else "document"
                    ),
                    document_checksum=digest,
                    native=attempt.native,
                    authorized_at=doc.dispatched_at,
                    observation="metadata_only"
                    if transports or registration.results
                    else "not_recorded",
                    response_checksum=checksum,
                    response_bytes=size,
                    authorization=authorization,
                )
            )
        if len({r.dispatch_id for r in results}) != len(results):
            raise InvalidMutation("Multiple dispatch types claim the same admitted Tool attempt")
        if any(r.dispatch_id not in {d.id for d in rows.documents} for r in rows.transports):
            raise InvalidMutation("Historical document transport has no collected dispatch")
        return results

    @staticmethod
    async def _captured_result_evidence(
        reads: _EvidenceReads,
        subject: AuthorizationSubject,
        scope: ResourceScope,
        targets: list[tuple[AuthorizationRequest, ResourceAttributes]],
        identity: UUID,
        *,
        kind: str,
        source: str,
        request_id: str,
        version: str,
        at: datetime,
        checksum: str,
        body: dict[str, Any],
        collector: UUID,
    ) -> None:
        evidence = await reads.get_evidence(subject, identity)
        if (
            evidence.tenant_id,
            evidence.organization_id,
            evidence.workspace_id,
            evidence.source_kind,
            evidence.source,
            evidence.request_id,
            evidence.service_or_model_version,
            evidence.data_time,
            evidence.checksum,
            evidence.verification_status,
            evidence.verification_details,
            evidence.schema_version,
            evidence.actor_id,
        ) != (
            scope.tenant_id,
            scope.organization_id,
            scope.workspace_id,
            kind,
            source,
            request_id,
            version,
            at,
            checksum,
            "verified",
            body,
            1,
            collector,
        ):
            raise InvalidMutation("Historical captured result Evidence differs from its original")
        targets.append(
            (
                AuthorizationRequest(Action.EVIDENCE_READ.value, "evidence", identity, scope),
                ResourceAttributes(status="active"),
            )
        )

    async def _original_preview_result(
        self,
        operation: ActivityOperation,
        request: TaskPublicationPreviewRequest,
        reads: _EvidenceReads,
        subject: AuthorizationSubject,
        scope: ResourceScope,
        targets: list[tuple[AuthorizationRequest, ResourceAttributes]],
    ) -> TaskAgentApprovalPreviewReference | None:
        saved = operation.external_receipt or {}
        if saved.get("capture") is None:
            return None
        doc = TaskPublicationPreviewEvidence.model_validate(saved["capture"])
        if (
            doc.dispatch.request != request
            or (operation.state, operation.completed_run_id, operation.result_digest)
            != (
                "applied",
                doc.dispatch.native.binding.run_id,
                payload_checksum(doc.model_dump(mode="json")),
            )
            or operation.outcome_verified_at is None
        ):
            raise InvalidMutation("Historical preview result differs from its captured operation")
        reference = doc.reference(uuid5(request.operation_id, "evidence"))
        await self._captured_result_evidence(
            reads,
            subject,
            scope,
            targets,
            reference.evidence_id,
            kind=PREVIEW_EVIDENCE_KIND,
            source=PREVIEW_EVIDENCE_SOURCE,
            request_id=str(request.operation_id),
            version=doc.preview.service_version,
            at=doc.preview.observed_at,
            checksum=publication_checksum(doc.preview),
            body=doc.model_dump(mode="json"),
            collector=doc.collector_principal_id,
        )
        return reference

    async def _publications(
        self,
        session: AsyncSession,
        source: EvaluationCaseNativeSources,
        rows: _Rows,
        registrations: dict[UUID, HistoricalCapabilityRegistration],
        reads: _EvidenceReads,
        subject: AuthorizationSubject,
        targets: list[tuple[AuthorizationRequest, ResourceAttributes]],
    ) -> list[HistoricalToolDispatch]:
        result = []
        seen = set()
        facts = PublicationFacts()
        for tool in rows.tools:
            registration = registrations[tool.id]
            operation = next(o for o in rows.operations if o.operation_id == tool.operation_id)
            if registration.kind == "publication_preview":
                request = TaskPublicationPreviewRequest.model_validate(tool.snapshot)
                SqlTaskPublicationPreviews._original(operation, tool, request)
                if operation.attempt_count == 0:
                    if operation.external_receipt is not None:
                        raise InvalidMutation("Unsent preview has fabricated dispatch facts")
                    continue
                if operation.attempt_count != 1:
                    raise InvalidMutation("Historical preview exceeds its one-send bound")
                saved = operation.external_receipt or {}
                doc = TaskPublicationPreviewDispatch.model_validate(saved.get("dispatch"))
                if doc.request != request:
                    raise InvalidMutation("Historical preview dispatch has different input")
                self._native(source, doc.native, request)
                capture = saved.get("capture")
                observed = (
                    TaskPublicationPreviewEvidence.model_validate(capture)
                    if capture is not None
                    else None
                )
                if observed is not None and observed.dispatch != doc:
                    raise InvalidMutation("Historical preview observation has a different dispatch")
                result.append(
                    HistoricalToolDispatch(
                        dispatch_id=operation.operation_id,
                        registration_id=tool.id,
                        kind="publication_preview",
                        document_checksum=payload_checksum(doc.model_dump(mode="json")),
                        native=doc.native,
                        authorized_at=doc.dispatched_at,
                        observation="metadata_only" if observed else "not_recorded",
                        response_checksum=observed.raw.checksum if observed else None,
                        response_bytes=observed.body_bytes if observed else None,
                        authorization=await self._publication_authorization(
                            rows, reads, subject, request, doc, doc.intent, targets
                        ),
                    )
                )
            elif registration.kind == "publication":
                write_request = TaskAgentStepRequest.model_validate(tool.snapshot)
                intent, checksum = facts._original(operation, tool, write_request)
                for op, sent, response in await facts._sends(
                    session, write_request, operation, intent, checksum
                ):
                    self._native(source, sent.native, write_request)
                    seen.add(op.operation_id)
                    result.append(
                        HistoricalToolDispatch(
                            dispatch_id=op.operation_id,
                            registration_id=tool.id,
                            kind="publication_lookup"
                            if sent.phase == "lookup"
                            else "publication_write",
                            document_checksum=payload_checksum(sent.model_dump(mode="json")),
                            native=sent.native,
                            authorized_at=sent.authorized_at,
                            observation="protocol_bytes_verified" if response else "not_recorded",
                            response_checksum=hashlib.sha256(response.raw_response).hexdigest()
                            if response
                            else None,
                            response_bytes=len(response.raw_response) if response else None,
                            authorization=await self._publication_authorization(
                                rows,
                                reads,
                                subject,
                                write_request,
                                sent,
                                intent,
                                targets,
                                write_checksum=checksum,
                            ),
                        )
                    )
        if seen != {
            o.operation_id
            for o in rows.operations
            if o.operation_type == PUBLICATION_SEND_OPERATION
        }:
            raise InvalidMutation("Historical publication has orphan or hidden physical requests")
        return result

    async def _publication_authorization(
        self,
        rows: _Rows,
        reads: _EvidenceReads,
        subject: AuthorizationSubject,
        request: TaskPublicationPreviewRequest | TaskAgentStepRequest,
        dispatch: TaskPublicationPreviewDispatch | TaskPublicationSendDocument,
        intent: DocumentPublicationIntent,
        targets: list[tuple[AuthorizationRequest, ResourceAttributes]],
        *,
        write_checksum: str | None = None,
    ) -> HistoricalPublicationAuthorization | None:
        identity = (
            dispatch.request.operation_id
            if isinstance(dispatch, TaskPublicationPreviewDispatch)
            else dispatch.operation_id
        )
        sidecar = next(
            (row for row in rows.authorizations if row.id == tool_authorization_identity(identity)),
            None,
        )
        if sidecar is None:
            return None
        if self._authorization_blobs is None:
            raise InvalidMutation("Publication authorization private reader is unavailable")
        c = (
            request.opening.decision.inputs.context
            if isinstance(request, TaskPublicationPreviewRequest)
            else request.decision.inputs.context
        )
        scope = ResourceScope(c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)

        async def current_sources() -> None:
            task = await self._tasks.get_task(subject, c.owner_id)
            if (task.id, task.tenant_id, task.organization_id, task.workspace_id) != (
                c.owner_id,
                c.scope.tenant_id,
                c.scope.organization_id,
                c.scope.workspace_id,
            ):
                raise InvalidMutation("Publication authorization Task source changed")
            attributes = ResourceAttributes(
                task.owner_principal_id, task.execution.state if task.execution else "pending"
            )
            required = [
                (AuthorizationRequest(Action.TASK_READ.value, "task", task.id, scope), attributes),
                (
                    AuthorizationRequest(
                        Action.EXECUTION_READ.value, "workflow_execution", task.id, scope
                    ),
                    attributes,
                ),
            ]
            if isinstance(request, TaskAgentStepRequest):
                if request.approval is None:
                    raise InvalidMutation("Publication authorization lacks its original approval")
                required.append(
                    (
                        AuthorizationRequest(
                            Action.APPROVAL_READ.value,
                            "approval",
                            request.approval.approval_id,
                            scope,
                        ),
                        attributes,
                    )
                )
            await require_current_actions(self._authorization, subject, tuple(required))
            for target in required:
                if target not in targets:
                    targets.append(target)

        return await historical_publication_authorization(
            reads,
            subject,
            self._authorization_blobs,
            request,
            dispatch,
            sidecar,
            self._environment,
            intent=intent,
            write_checksum=write_checksum,
            require_current_sources=current_sources,
        )

    async def read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCaseCapabilitySources:
        try:
            async with asyncio.timeout(75):
                if self._materialization is not None:
                    return await self._materialization.read(
                        self, "capabilities", subject, source, lambda: self._read(subject, source)
                    )
                return await self._read(subject, source)
        except TimeoutError:
            raise InvalidMutation("Historical capability reads exceeded their bound") from None
        except (ValueError, KeyError, OSError):
            raise InvalidMutation(
                "Historical capability sources are invalid or unavailable"
            ) from None

    async def _read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCaseCapabilitySources:
        source = EvaluationCaseNativeSources.model_validate(source.model_dump())
        if source.runs[-1].status in {"running", "continued_as_new"}:
            raise InvalidMutation("Historical capabilities require a closed native Task chain")
        decisions = await self._decisions.read(subject, source)
        original_decisions = payload_checksum(decisions.model_dump(mode="json"))
        task = await self._tasks.get_task(subject, source.task_id)
        scope = ResourceScope(
            subject.tenant_id,
            source.runs[0].target.organization_id,
            source.runs[0].target.workspace_id,
        )
        if (task.id, task.tenant_id, task.organization_id, task.workspace_id) != (
            source.task_id,
            scope.tenant_id,
            scope.organization_id,
            scope.workspace_id,
        ):
            raise InvalidMutation("Historical capability Task belongs to another scope")
        task_stamp = hashlib.sha256(
            json.dumps(asdict(task), sort_keys=True, default=str).encode()
        ).hexdigest()
        task_attributes = ResourceAttributes(
            task.owner_principal_id, task.execution.state if task.execution else "pending"
        )
        targets = [
            (
                AuthorizationRequest(Action.TASK_READ.value, "task", source.task_id, scope),
                task_attributes,
            ),
            (
                AuthorizationRequest(
                    Action.EXECUTION_READ.value, "workflow_execution", source.task_id, scope
                ),
                task_attributes,
            ),
        ]
        await require_current_actions(self._authorization, subject, tuple(targets))
        reads = _EvidenceReads(self._artifacts, subject)
        async with self._sessions() as session:
            rows = await _rows(session, subject.tenant_id, source.task_id)
            stamp = rows.stamp()
            registrations = {
                r.id: await self._registration(subject, source, decisions, rows, r, targets)
                for r in cast(tuple[SkillRun | ToolCall, ...], (*rows.skills, *rows.tools))
            }
            if len(registrations) != len(rows.skills) + len(rows.tools):
                raise InvalidMutation("Historical capability registration identities collide")
            if {
                o.operation_id
                for o in rows.operations
                if o.operation_type != PUBLICATION_SEND_OPERATION
            } != {r.operation_id for r in registrations.values()}:
                raise InvalidMutation("Historical capability has orphan operation facts")
            roots = {
                r.registration_id
                for r in cast(
                    tuple[SkillAttempt | ToolCallAttempt | SkillRunResult | ToolCallResult, ...],
                    (
                        *rows.skill_attempts,
                        *rows.tool_attempts,
                        *rows.skill_results,
                        *rows.tool_results,
                    ),
                )
            }
            if roots - registrations.keys():
                raise InvalidMutation("Historical capability has orphan admission or result facts")
            if sum(len(r.attempts) for r in registrations.values()) != len(
                rows.skill_attempts
            ) + len(rows.tool_attempts):
                raise InvalidMutation("Historical admission kind or registration differs")
            for root in registrations.values():
                results = tuple(
                    [
                        await self._result(session, subject, reads, r, root, scope, targets)
                        for r in cast(
                            tuple[SkillRunResult | ToolCallResult, ...],
                            (*rows.skill_results, *rows.tool_results),
                        )
                        if r.registration_id == root.registration_id
                    ]
                )
                registrations[root.registration_id] = root.model_copy(update={"results": results})
            all_results = {
                r.result_id: (root, r) for root in registrations.values() for r in root.results
            }
            if len(all_results) != len(rows.skill_results) + len(rows.tool_results):
                raise InvalidMutation("Historical capability results are duplicated")
            for root, r in all_results.values():
                for child_id in r.child_result_ids:
                    child = all_results.get(child_id)
                    if child is None or child[0].parent_skill_run_id != root.registration_id:
                        raise InvalidMutation(
                            "Historical Skill result has absent or unrelated Tool children"
                        )
            dispatches = await self._dispatches(source, rows, registrations, reads, subject)
            dispatches.extend(
                await self._publications(
                    session, source, rows, registrations, reads, subject, targets
                )
            )
            by_native_request: dict[str, list[UUID]] = {}
            original_requests: dict[str, TaskAgentStepRequest | TaskPublicationPreviewRequest] = {}
            for raw_root in cast(tuple[SkillRun | ToolCall, ...], (*rows.skills, *rows.tools)):
                operation = next(
                    o for o in rows.operations if o.operation_id == raw_root.operation_id
                )
                frame = self._request(raw_root, operation)[0]
                parent = frame.parent if isinstance(frame, TaskAgentNestedToolRequest) else frame
                digest = (
                    parent.checksum
                    if isinstance(parent, TaskPublicationPreviewRequest)
                    else task_step_request_checksum(parent)
                )
                by_native_request.setdefault(digest, []).append(raw_root.id)
                if digest in original_requests and original_requests[digest] != parent:
                    raise InvalidMutation("Capability sources disagree on the complete request")
                original_requests[digest] = parent
            native_activities = []
            for run in source.runs:
                for activity in run.activities:
                    fact = activity.fact
                    if isinstance(fact, (NativeStepFact, NativePublicationPreviewFact)):
                        digest = (
                            fact.request.checksum
                            if isinstance(fact, NativePublicationPreviewFact)
                            else task_step_request_checksum(fact.request)
                        )
                        native_activities.append(
                            HistoricalCapabilityActivity(
                                run_id=run.target.run_id,
                                activity_id=activity.activity_id,
                                scheduled_event_id=activity.scheduled_event_id,
                                kind="publication_preview"
                                if isinstance(fact, NativePublicationPreviewFact)
                                else "step",
                                state=activity.state,
                                failure_code=activity.failure_code,
                                registration_ids=tuple(sorted(by_native_request.get(digest, []))),
                                original_request=original_requests.get(digest),
                            )
                        )
            dispatch_ids = {d.dispatch_id for d in dispatches}
            for key, root in tuple(registrations.items()):
                registrations[key] = root.model_copy(
                    update={
                        "attempts": tuple(
                            a.model_copy(
                                update={
                                    "dispatch_status": "not_applicable"
                                    if root.kind == "skill_run"
                                    else (
                                        "authorized"
                                        if uuid5(a.attempt_id, "dispatch") in dispatch_ids
                                        else "missing_for_recorded_result"
                                        if any(r.attempt_id == a.attempt_id for r in root.results)
                                        else "not_recorded"
                                    )
                                }
                            )
                            for a in root.attempts
                        )
                    }
                )
            original_results: dict[
                tuple[str, str], TaskAgentReceipt | TaskAgentApprovalPreviewReference
            ] = {}
            for run in source.runs:
                for activity in run.activities:
                    fact = activity.fact
                    if isinstance(fact, NativeStepFact) and fact.result is not None:
                        item = all_results.get(fact.result.execution_id)
                        if item is None:
                            # Publication result graphs are stored on their original operation,
                            # not in the legacy ToolCallResult table. Do not invent one here.
                            publication = next(
                                (
                                    r
                                    for r in registrations.values()
                                    if r.kind == "publication"
                                    and r.operation_id == capability_operation_id(fact.request)
                                ),
                                None,
                            )
                            if publication is None:
                                raise InvalidMutation(
                                    "Native capability result is absent from SQL sources"
                                )
                            operation = next(
                                o
                                for o in rows.operations
                                if o.operation_id == publication.operation_id
                            )
                            saved_result = (operation.external_receipt or {}).get("result")
                            if saved_result is None:
                                raise InvalidMutation(
                                    "Native publication result differs from its captured metadata"
                                )
                            publication_result = TaskPublicationResultDocument.model_validate(
                                saved_result
                            )
                            receipt = publication_result.task_receipt()
                            await self._captured_result_evidence(
                                reads,
                                subject,
                                scope,
                                targets,
                                publication_result.evidence_id,
                                kind=PUBLICATION_RESULT_KIND,
                                source=PUBLICATION_RESULT_SOURCE,
                                request_id=str(publication_result.registration_id),
                                version=publication_result.receipt.service_version,
                                at=publication_result.receipt.committed_at,
                                checksum=publication_checksum(publication_result),
                                body=publication_result.model_dump(mode="json"),
                                collector=publication_result.collector_principal_id,
                            )
                        else:
                            registration, original = item
                            receipt = TaskAgentReceipt(
                                execution_id=original.result_id,
                                step_key=registration.step_key,
                                capability=registration.capability,
                                output=original.output,
                                evidence_id=original.evidence_id,
                                evidence_checksum=original.checksum,
                                tool_operations=len(original.child_result_ids)
                                + (1 if registration.kind == "tool_call" else 0),
                            )
                        if receipt != fact.result:
                            raise InvalidMutation(
                                "Native capability receipt differs from its original result"
                            )
                        original_results[(run.target.run_id, activity.activity_id)] = receipt
                    elif isinstance(fact, NativePublicationPreviewFact):
                        original_request = original_requests.get(fact.request.checksum)
                        if not isinstance(original_request, TaskPublicationPreviewRequest):
                            continue
                        operation = next(
                            o
                            for o in rows.operations
                            if o.operation_id == original_request.operation_id
                        )
                        preview_result = await self._original_preview_result(
                            operation, original_request, reads, subject, scope, targets
                        )
                        if preview_result is not None:
                            if fact.result is not None and preview_result != fact.result:
                                raise InvalidMutation(
                                    "Native preview receipt differs from its original result"
                                )
                            original_results[(run.target.run_id, activity.activity_id)] = (
                                preview_result
                            )
            native_activities = [
                activity.model_copy(
                    update={
                        "original_result": original_results.get(
                            (activity.run_id, activity.activity_id)
                        )
                    }
                )
                for activity in native_activities
            ]
            if (await _rows(session, subject.tenant_id, source.task_id)).stamp() != stamp:
                raise InvalidMutation("Historical capability rows changed during source reads")
        if (
            payload_checksum((await self._decisions.read(subject, source)).model_dump(mode="json"))
            != original_decisions
        ):
            raise InvalidMutation(
                "Historical model/decision sources changed during capability reads"
            )
        async with self._sessions() as session:
            if (await _rows(session, subject.tenant_id, source.task_id)).stamp() != stamp:
                raise InvalidMutation("Historical capability rows changed after model reads")
            for source_root in cast(tuple[SkillRun | ToolCall, ...], (*rows.skills, *rows.tools)):
                await self._registration(subject, source, decisions, rows, source_root, targets)
            for row in cast(
                tuple[SkillRunResult | ToolCallResult, ...],
                (*rows.skill_results, *rows.tool_results),
            ):
                await self._result(
                    session, subject, reads, row, registrations[row.registration_id], scope, targets
                )
        await reads.recheck()
        current_task = await self._tasks.get_task(subject, source.task_id)
        if (
            hashlib.sha256(
                json.dumps(asdict(current_task), sort_keys=True, default=str).encode()
            ).hexdigest()
            != task_stamp
        ):
            raise InvalidMutation("Historical Task changed during capability source reads")
        await require_current_actions(self._authorization, subject, tuple(targets))
        reserved = len(rows.tool_attempts) + sum(
            o.attempt_count > 0
            for o in rows.operations
            if o.operation_type in {PREVIEW_OPERATION, PUBLICATION_SEND_OPERATION}
        )
        return EvaluationCaseCapabilitySources(
            decisions=decisions,
            sql_source_checksum=stamp,
            registrations=tuple(registrations.values()),
            dispatches=tuple(dispatches),
            native_activities=tuple(native_activities),
            reserved_tool_operations=reserved,
            exceeds_task_tool_limit=reserved > 4,
        )
