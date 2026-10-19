"""Historical captured publication graphs, never execution or independent service proof."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid5

from gridcrew_application import (
    AuthorizationRequest,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.agent_decisions import materialize_checked_step
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.policy import Action
from gridcrew_contracts.assembly import AssetVersionContract, FrozenContract, PayloadReference
from gridcrew_contracts.document_publications import (
    PUBLICATION_CONNECTOR_BINDING,
    PUBLICATION_TOOL_BINDING,
    DocumentPublicationInput,
    DocumentPublicationIntent,
    DocumentPublicationPreview,
    DocumentPublicationReceipt,
    DocumentPublicationWrite,
    publication_checksum,
)
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot, assembly_bytes
from gridcrew_contracts.evaluation_approvals import HistoricalNativeApproval
from gridcrew_contracts.evaluation_capabilities import HistoricalCapabilityRegistration
from gridcrew_contracts.evaluation_contents import HistoricalPublicationContent
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeRun,
    NativePublicationPreviewFact,
    NativeStepFact,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent import TaskAgentStep, TaskAgentStepRequest
from gridcrew_contracts.task_agent_approval_round import (
    TaskAgentApprovalWorkflowInput,
    agent_approval_workflow_input,
)
from gridcrew_contracts.task_publication_previews import (
    PREVIEW_EVIDENCE_KIND,
    PREVIEW_EVIDENCE_SOURCE,
    TaskPublicationPreviewEvidence,
    TaskPublicationPreviewRequest,
    TaskPublicationPreviewTarget,
)
from gridcrew_contracts.task_publication_results import (
    PUBLICATION_RESULT_KIND,
    PUBLICATION_RESULT_SOURCE,
    TaskPublicationResultDocument,
)
from gridcrew_domain.assembly import AssetKind, payload_checksum
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.approval_facts import _outcome_from_decision
from gridcrew_persistence.evaluation_model_sources import _EvidenceReads, _value
from gridcrew_persistence.models import (
    ActivityOperation,
    Approval,
    ApprovalDecision,
    ApprovalRound,
    ArtifactEvidenceLink,
    CommandReceipt,
    EmployeeRelease,
    Principal,
    Task,
    TaskCommand,
)
from gridcrew_persistence.publication_facts import PublicationFacts
from gridcrew_persistence.selected_permissions import require_current_actions
from gridcrew_persistence.task_agent_approval_documents import load_approval_document

if TYPE_CHECKING:
    from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources, _Read


def _stamp(rows: tuple[Any, ...]) -> str:
    return payload_checksum(
        [{k: _value(getattr(r, k)) for k in r.__mapper__.column_attrs.keys()} for r in rows]
    )


@dataclass
class HistoricalPublicationContents:
    parent: SqlEvaluationContentSources
    state: _Read
    native: EvaluationCaseNativeSources
    environments: ConnectorEnvironmentService
    watched: list[tuple[Select[Any], str]] = field(default_factory=list)
    environment_versions: dict[AssetVersionContract, object] = field(default_factory=dict)
    registry_versions: dict[AssetVersionContract, tuple[object, object]] = field(
        default_factory=dict
    )
    approvals: list[tuple[UUID, object]] = field(default_factory=list)
    native_approvals: list[
        tuple[
            EvaluationNativeRun,
            TaskAgentStepRequest,
            TaskAgentApprovalWorkflowInput,
            HistoricalNativeApproval,
        ]
    ] = field(default_factory=list)
    reads: _EvidenceReads = field(init=False)

    def __post_init__(self) -> None:
        self.reads = _EvidenceReads(self.parent._inventory._artifacts, self.state.subject)

    async def _watch(self, session: AsyncSession, query: Select[Any]) -> Any:
        query = query.limit(2).execution_options(populate_existing=True)
        rows = tuple(await session.scalars(query))
        if len(rows) != 1 or len(self.watched) >= 2048:
            raise InvalidMutation("Historical publication has missing or ambiguous source rows")
        self.watched.append((query, _stamp(rows)))
        return rows[0]

    async def _actions(self) -> None:
        await require_current_actions(
            self.parent._inventory._authorization, self.state.subject, tuple(self.state.targets)
        )

    async def _evidence(
        self,
        identity: UUID,
        *,
        kind: str,
        source: str,
        request_id: str,
        version: str,
        at: object,
        checksum: str,
        body: dict[str, Any],
        collector: UUID,
    ) -> None:
        row = await self.reads.get_evidence(self.state.subject, identity)
        scope = self.state.scope
        if (
            row.tenant_id,
            row.organization_id,
            row.workspace_id,
            row.source_kind,
            row.source,
            row.request_id,
            row.service_or_model_version,
            row.data_time,
            row.checksum,
            row.verification_status,
            row.verification_details,
            row.schema_version,
            row.actor_id,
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
            raise InvalidMutation(
                "Historical publication Evidence differs from its original capture"
            )
        self.state.targets.append(
            (
                AuthorizationRequest(Action.EVIDENCE_READ.value, "evidence", identity, scope),
                ResourceAttributes(status="active"),
            )
        )

    async def _artifact(
        self,
        session: AsyncSession,
        pin: PayloadReference,
        evidence: UUID,
        link_id: UUID,
        relation: str,
        collector: UUID,
        expected: bytes | None = None,
    ) -> bytes:
        link = await self._watch(
            session,
            select(ArtifactEvidenceLink).where(
                ArtifactEvidenceLink.tenant_id == self.state.subject.tenant_id,
                ArtifactEvidenceLink.id == link_id,
            ),
        )
        if (
            link.artifact_id,
            link.artifact_version,
            link.evidence_id,
            link.relation_type,
            link.status,
            link.created_by,
        ) != (
            pin.artifact_id,
            pin.artifact_version,
            evidence,
            relation,
            "active",
            collector,
        ):
            raise InvalidMutation("Historical publication Artifact association changed")
        loaded = await self.parent._download(self.state, pin, 8192)
        metadata = self.state.artifacts[pin][1]
        if (
            loaded.media_type != "application/json"
            or metadata.created_by != collector
            or (expected is not None and loaded.content != expected)
        ):
            raise InvalidMutation("Historical publication bytes or independent collector differ")
        decode_json(loaded.content, max_bytes=8192)
        return loaded.content

    async def _registry(self, ref: AssetVersionContract) -> Any:
        registry, subject = self.parent._inventory._registry, self.state.subject
        kind = AssetKind(ref.kind)
        obj = await registry.get_object(subject, kind, ref.object_id)
        version = await registry.get_version(subject, kind, ref.object_id, ref.version)
        value = (obj, version)
        if self.registry_versions.setdefault(ref, value) != value:
            raise InvalidMutation("Historical publication Registry metadata changed")
        if version.reference.to_payload() != ref.model_dump(mode="json"):
            raise InvalidMutation("Historical publication Registry version differs")
        self.state.targets.append(
            (
                AuthorizationRequest(
                    Action.CONNECTOR_READ.value
                    if kind is AssetKind.CONNECTOR
                    else Action.TOOL_READ.value,
                    ref.kind,
                    ref.object_id,
                    ResourceScope(obj.tenant_id, obj.organization_id, obj.workspace_id),
                ),
                ResourceAttributes(obj.owner_principal_id, obj.status),
            )
        )
        return version

    async def _intent(
        self,
        session: AsyncSession,
        request: TaskAgentStepRequest | TaskPublicationPreviewRequest,
        intent: DocumentPublicationIntent,
        parameters: DocumentPublicationInput,
    ) -> bytes:
        inputs = (
            request.opening.decision.inputs
            if isinstance(request, TaskPublicationPreviewRequest)
            else request.decision.inputs
        )
        c = inputs.context
        if (
            intent.parameters != parameters
            or intent.parameters.source not in inputs.input_references
            or (
                intent.scope,
                intent.task_id,
                intent.release,
                intent.input_revision,
                intent.input_digest,
            )
            != (c.scope, c.owner_id, c.release, c.input_revision, c.input_digest)
        ):
            raise InvalidMutation(
                "Historical publication intent differs from original checked parameters"
            )
        release = await self._watch(
            session,
            select(EmployeeRelease).where(
                EmployeeRelease.tenant_id == c.scope.tenant_id,
                EmployeeRelease.id == c.release.object_id,
            ),
        )
        body = AssembledReleaseSnapshot.model_validate(release.snapshot)
        if (
            release.source_kind,
            release.release_version,
            release.checksum,
            payload_checksum(release.snapshot),
            body.scope,
        ) != (
            "assembly",
            c.release.version,
            c.release.checksum,
            c.release.checksum,
            c.release.scope,
        ) or intent.environment not in body.content.environments:
            raise InvalidMutation("Historical publication Release or environment pin changed")
        tool = await self._registry(intent.tool)
        connector = await self._registry(intent.connector)
        if (
            tool.definition.binding.binding_id != PUBLICATION_TOOL_BINDING
            or connector.definition.binding.binding_id != PUBLICATION_CONNECTOR_BINDING
            or len(tool.definition.dependencies) != 1
            or tool.definition.dependencies[0] != connector.descriptor()
        ):
            raise InvalidMutation("Historical publication has another concrete Tool/Connector")
        nodes = {n.descriptor.reference: n for n in body.dependency_manifest.nodes}
        if (
            any(ref not in nodes for ref in (intent.tool, intent.connector, intent.environment))
            or nodes[intent.tool].descriptor.model_dump(mode="json")
            != tool.descriptor().to_payload()
            or nodes[intent.connector].descriptor.model_dump(mode="json")
            != connector.descriptor().to_payload()
            or not any(
                d.reference == intent.connector for d in nodes[intent.environment].dependencies
            )
        ):
            raise InvalidMutation(
                "Historical publication is outside its original dependency closure"
            )
        env = await self.environments.get_version(self.state.subject, intent.environment)
        if self.environment_versions.setdefault(intent.environment, env) != env or (
            env.snapshot.definition.connector.reference,
            env.snapshot.definition.target.target_key,
            env.snapshot.definition.target_checksum,
        ) != (intent.connector, intent.target_key, intent.target_checksum):
            raise InvalidMutation("Historical publication environment source changed")
        obj = env.object
        self.state.targets.append(
            (
                AuthorizationRequest(
                    Action.CONNECTOR_READ.value,
                    "connector_environment",
                    obj.id,
                    ResourceScope(obj.tenant_id, obj.organization_id, obj.workspace_id),
                ),
                ResourceAttributes(obj.owner_principal_id, obj.status),
            )
        )
        source = await self.parent._download(self.state, parameters.source, 65536)
        if (source.media_type, source.size_bytes) != (intent.media_type, intent.size_bytes):
            raise InvalidMutation("Historical publication original source bytes differ")
        source.content.decode("utf-8", errors="strict")
        if source.media_type == "application/json":
            decode_json(source.content, max_bytes=65536)
        return source.content

    async def _collector(self, session: AsyncSession, identity: UUID, executor: UUID) -> None:
        row = await self._watch(session, select(Principal).where(Principal.id == identity))
        if row.actor_type != "service" or identity == executor:
            raise InvalidMutation("Historical publication collector is not independent")
        # Inactive historical collectors remain facts, never current execution identities.

    async def _parameters(
        self,
        session: AsyncSession,
        root: HistoricalCapabilityRegistration,
        request: TaskAgentStepRequest | TaskPublicationPreviewRequest,
    ) -> DocumentPublicationInput | None:
        checked = self.state.analysis.checks.get(root.decision_evidence_id)
        if checked is None:
            return None
        step = next((s for s in checked.steps if s.proposal.step_key == root.step_key), None)
        if step is None or step.proposal.capability != root.capability:
            raise InvalidMutation("Historical publication differs from its original checked step")
        contract = step.contract
        if (
            contract not in self.parent._contracts
            or contract.binding.binding_id != PUBLICATION_TOOL_BINDING
            or contract.effect != "write"
            or contract.input_type is not DocumentPublicationInput
            or (
                contract.binding.implementation_digest,
                contract.binding.input_schema_checksum,
                contract.binding.output_schema_checksum,
            )
            != (root.implementation_digest, root.input_schema_checksum, root.output_schema_checksum)
        ):
            return None
        prior: dict[str, FrozenContract] = {}
        if isinstance(request, TaskAgentStepRequest):
            if (
                request.step
                != TaskAgentStep(
                    step_key=step.proposal.step_key,
                    capability=step.proposal.capability,
                    depends_on=step.proposal.depends_on,
                    tool_operations=contract.tool_operations,
                )
                or len(request.dependencies) != len(step.proposal.depends_on)
                or {r.step_key for r in request.dependencies} != set(step.proposal.depends_on)
            ):
                raise InvalidMutation(
                    "Historical publication lost its original planned dependencies"
                )
            for receipt in request.dependencies:
                row = self.parent._receipt(self.state, receipt)
                previous_root = next(
                    r
                    for r in self.state.inventory.registrations
                    if r.registration_id == row.registration_id
                )
                if (
                    previous_root.decision_evidence_id != root.decision_evidence_id
                    or previous_root.parent_skill_run_id is not None
                    or previous_root.created_at > root.created_at
                ):
                    raise InvalidMutation(
                        "Historical publication depends on another decision or later result"
                    )
                value = await self.parent._one(session, self.state, row)
                if value is None:
                    return None
                prior[receipt.step_key] = value[1]
        parameters = materialize_checked_step(checked.steps, root.step_key, prior)
        if not isinstance(parameters, DocumentPublicationInput):
            raise InvalidMutation("Historical publication has another typed input")
        return parameters

    def _native_result(
        self, request: TaskAgentStepRequest | TaskPublicationPreviewRequest, expected: object | None
    ) -> bool:
        facts = [
            a.fact
            for run in self.native.runs
            for a in run.activities
            if isinstance(a.fact, (NativeStepFact, NativePublicationPreviewFact))
            and a.fact.request == request
        ]
        if len(facts) != 1:
            raise InvalidMutation("Historical publication has no unique native Activity")
        fact = facts[0]
        assert isinstance(fact, (NativeStepFact, NativePublicationPreviewFact))
        if fact.result is not None and fact.result != expected:
            raise InvalidMutation(
                "Historical publication native result differs from its actual capture"
            )
        return fact.result is not None

    async def _preview(
        self,
        session: AsyncSession,
        root: HistoricalCapabilityRegistration,
        operation: ActivityOperation,
        request: TaskPublicationPreviewRequest,
        parameters: DocumentPublicationInput,
    ) -> HistoricalPublicationContent:
        saved = operation.external_receipt or {}
        if saved.get("capture") is None:
            native = self._native_result(request, None)
            return HistoricalPublicationContent(
                registration_id=root.registration_id,
                kind="publication_preview",
                verification="not_sent" if operation.attempt_count == 0 else "outcome_unknown",
                native_result_recorded=native,
            )
        doc = TaskPublicationPreviewEvidence.model_validate(saved["capture"])
        reference = doc.reference(uuid5(request.operation_id, "evidence"))
        native = self._native_result(request, reference)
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
            raise InvalidMutation("Historical preview is not its exact captured operation")
        await self._intent(session, request, doc.dispatch.intent, parameters)
        await self._collector(
            session,
            doc.collector_principal_id,
            request.opening.decision.inputs.context.actor_principal_id,
        )
        await self._evidence(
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
        for kind, pin, expected in (
            ("raw", doc.raw, None),
            (
                "target",
                doc.target,
                assembly_bytes(
                    TaskPublicationPreviewTarget(intent=doc.dispatch.intent).model_dump(mode="json")
                ),
            ),
            ("parameters", doc.parameters, assembly_bytes(parameters.model_dump(mode="json"))),
        ):
            raw = await self._artifact(
                session,
                pin,
                reference.evidence_id,
                uuid5(request.operation_id, "preview-" + kind + "-link"),
                "publication_preview_" + kind,
                doc.collector_principal_id,
                expected,
            )
            if kind == "raw" and (
                len(raw) != doc.body_bytes
                or DocumentPublicationPreview.model_validate(decode_json(raw, max_bytes=8192))
                != doc.preview
            ):
                raise InvalidMutation(
                    "Historical preview raw HTTP bytes differ from its original receipt"
                )
        return HistoricalPublicationContent(
            registration_id=root.registration_id,
            kind="publication_preview",
            verification="captured_graph_verified",
            native_result_recorded=native,
            evidence_id=reference.evidence_id,
            raw_checksum=doc.raw.checksum,
            parameter_checksum=publication_checksum(parameters),
        )

    async def _approval(
        self,
        session: AsyncSession,
        request: TaskAgentStepRequest,
        doc: TaskPublicationResultDocument,
        parameters: DocumentPublicationInput,
    ) -> tuple[Literal["stored_subject_only", "native_outcome_verified"], str | None]:
        a = request.approval
        if a is None:
            raise InvalidMutation("Historical publication has no original approval reference")
        task = await self.parent._inventory._tasks.get_task(self.state.subject, self.native.task_id)
        self.state.targets.append(
            (
                AuthorizationRequest(
                    Action.APPROVAL_READ.value, "approval", a.approval_id, self.state.scope
                ),
                ResourceAttributes(
                    task.owner_principal_id, task.execution.state if task.execution else "pending"
                ),
            )
        )
        await self._actions()
        raw_task = await self._watch(
            session, select(Task).where(Task.tenant_id == task.tenant_id, Task.id == task.id)
        )
        prepared, ref = await load_approval_document(session, raw_task, a.preparation_operation_id)
        self.approvals.append((a.preparation_operation_id, (prepared, ref)))
        step = next(
            (s for s in prepared.subject.steps if s.step_key == request.step.step_key), None
        )
        protected = next(
            (p for p in prepared.parameters if p.step_key == request.step.step_key), None
        )
        if (
            (
                ref.approval_id,
                ref.document_checksum,
                ref.subject_checksum,
                ref.round,
                ref.deadline_at,
                prepared.request.decision,
                prepared.subject.plan_checksum,
            )
            != (
                a.approval_id,
                a.preparation_checksum,
                a.subject_digest,
                a.round,
                a.approval_deadline,
                request.decision,
                a.plan_checksum,
            )
            or step is None
            or protected is None
            or step.preview != doc.preview
            or step.capability != request.step.capability
            or protected.parameters_json.encode()
            != assembly_bytes(parameters.model_dump(mode="json"))
            or step.parameters_checksum != publication_checksum(parameters)
        ):
            raise InvalidMutation(
                "Historical publication differs from its protected approval subject"
            )
        previews = [
            r
            for r in self.state.rows.tools
            if (
                next(o for o in self.state.rows.operations if o.operation_id == r.operation_id)
            ).operation_type
            == "task_publication_preview"
            and TaskPublicationPreviewRequest.model_validate(r.snapshot).opening.decision
            == prepared.request.decision
            and TaskPublicationPreviewRequest.model_validate(r.snapshot).opening.plan_checksum
            == prepared.request.plan_checksum
            and TaskPublicationPreviewRequest.model_validate(r.snapshot).requirement.step_key
            == request.step.step_key
            and TaskPublicationPreviewRequest.model_validate(r.snapshot).requirement.capability
            == request.step.capability
        ]
        if len(previews) != 1:
            raise InvalidMutation("Historical approved publication has no unique original preview")
        preview_op = next(
            o for o in self.state.rows.operations if o.operation_id == previews[0].operation_id
        )
        capture = TaskPublicationPreviewEvidence.model_validate(
            (preview_op.external_receipt or {}).get("capture")
        )
        if (
            capture.reference(doc.preview.evidence_id) != doc.preview
            or capture.dispatch.intent != doc.intent
            or capture.preview
            != PublicationFacts()._preview(
                next(
                    o
                    for o in self.state.rows.operations
                    if o.operation_id == doc.registration_operation_id
                )
            )
        ):
            raise InvalidMutation("Historical publication replaced its actual approved preview")
        if a.max_output_bytes is not None and doc.intent.size_bytes > a.max_output_bytes:
            raise InvalidMutation(
                "Historical publication violates its recorded approval byte limit"
            )
        native_reader = self.parent._native_approvals
        if native_reader is None:
            return "stored_subject_only", None
        frame = agent_approval_workflow_input(prepared, ref)
        parents = [r for r in self.native.runs if r.target.run_id == frame.parent.run_id]
        if len(parents) != 1:
            raise InvalidMutation("Historical approval has no unique original parent Run")
        proof = await native_reader.read_approval(parents[0], request, frame)
        outcome = proof.outcome
        if (
            proof.parent_history_checksum != parents[0].history_checksum
            or (proof.child_workflow_id, proof.child_run_id)
            != (a.child_workflow_id, a.child_run_id)
            or payload_checksum(outcome.model_dump(mode="json")) != a.outcome_checksum
        ):
            raise InvalidMutation(
                "Historical approval native source differs from its execution reference"
            )
        approval = await self._watch(
            session,
            select(Approval).where(
                Approval.tenant_id == frame.tenant_id,
                Approval.id == frame.approval_id,
                Approval.task_id == frame.task_id,
            ),
        )
        round_row = await self._watch(
            session,
            select(ApprovalRound).where(
                ApprovalRound.tenant_id == frame.tenant_id,
                ApprovalRound.approval_id == frame.approval_id,
                ApprovalRound.round == frame.round,
            ),
        )
        decision = await self._watch(
            session,
            select(ApprovalDecision).where(
                ApprovalDecision.tenant_id == frame.tenant_id,
                ApprovalDecision.approval_id == frame.approval_id,
                ApprovalDecision.round == frame.round,
            ),
        )
        command = await self._watch(
            session,
            select(TaskCommand).where(
                TaskCommand.tenant_id == frame.tenant_id,
                TaskCommand.task_id == frame.task_id,
                TaskCommand.command_id == outcome.command_id,
            ),
        )
        receipt = await self._watch(
            session,
            select(CommandReceipt).where(
                CommandReceipt.tenant_id == frame.tenant_id,
                CommandReceipt.command_id == outcome.command_id,
                CommandReceipt.phase == "completed",
            ),
        )
        actor = await self._watch(
            session, select(Principal).where(Principal.id == outcome.decided_by)
        )
        if (
            approval.approval_type != "agent_plan"
            or (
                round_row.target_action,
                round_row.subject_digest,
                round_row.input_revision_id,
                round_row.risk_level,
                round_row.approver_principal_id,
                round_row.escalation_principal_id,
                round_row.deadline_at,
                round_row.child_workflow_id,
                round_row.child_run_id,
                round_row.status_view,
            )
            != (
                frame.target_action,
                frame.subject_digest,
                frame.input_revision_id,
                frame.risk_level,
                frame.approver_principal_id,
                frame.escalation_principal_id,
                frame.deadline_at,
                proof.child_workflow_id,
                proof.child_run_id,
                outcome.decision,
            )
            or _outcome_from_decision(round_row, decision) != outcome
            or actor.actor_type != "human"
            or decision.authorization_result.get("allowed") is not True
            or decision.authorization_result.get("subject_digest") != frame.subject_digest
            or (
                command.command_type,
                command.target_approval_round,
                command.actor_id,
                command.organization_id,
                command.workspace_id,
                command.payload.get("approval_id"),
                command.payload.get("subject_digest"),
                command.payload.get("decision"),
                command.payload.get("conditions") or None,
            )
            != (
                "approval_decide",
                frame.round,
                frame.approver_principal_id,
                self.state.scope.organization_id,
                self.state.scope.workspace_id,
                str(frame.approval_id),
                frame.subject_digest,
                outcome.decision,
                outcome.conditions.model_dump(exclude_none=True) if outcome.conditions else None,
            )
            or (
                receipt.run_id,
                receipt.result_code,
                receipt.result_summary.get("round"),
                receipt.result_summary.get("decision"),
            )
            != (proof.child_run_id, outcome.decision, frame.round, outcome.decision)
        ):
            raise InvalidMutation(
                "Historical native approval differs from its durable human outcome"
            )
        if (
            sum(r.history_bytes for r in self.native.runs)
            + sum(p.child_history_bytes for _, _, _, p in self.native_approvals)
            + proof.child_history_bytes
            > 8388608
        ):
            raise InvalidMutation("Historical approval case exceeds its native byte bound")
        self.native_approvals.append((parents[0], request, frame, proof))
        return "native_outcome_verified", payload_checksum(proof.model_dump(mode="json"))

    async def _publication(
        self,
        session: AsyncSession,
        root: HistoricalCapabilityRegistration,
        operation: ActivityOperation,
        request: TaskAgentStepRequest,
        parameters: DocumentPublicationInput,
    ) -> HistoricalPublicationContent:
        facts = PublicationFacts()
        intent, write_hash = facts._original(
            operation,
            next(t for t in self.state.rows.tools if t.id == root.registration_id),
            request,
        )
        content = await self._intent(session, request, intent, parameters)
        physical = await facts.physical_result(session, request)
        saved = (operation.external_receipt or {}).get("result")
        if saved is None:
            native = self._native_result(request, None)
            return HistoricalPublicationContent(
                registration_id=root.registration_id,
                kind="publication",
                verification="physical_receipt_only"
                if physical
                else "not_sent"
                if operation.attempt_count == 0
                else "outcome_unknown",
                native_result_recorded=native,
            )
        doc = TaskPublicationResultDocument.model_validate(saved)
        if physical is None or (
            doc.intent,
            doc.lookup,
            doc.write,
            doc.receipt,
            doc.received_at,
            doc.body_bytes,
        ) != (
            physical.intent,
            physical.lookup,
            physical.write,
            physical.receipt,
            physical.response.observed_at,
            len(physical.response.raw_response),
        ):
            raise InvalidMutation(
                "Historical publication result differs from its physical response graph"
            )
        native = self._native_result(request, doc.task_receipt())
        approval_verification, approval_checksum = await self._approval(
            session, request, doc, parameters
        )
        await self._collector(
            session, doc.collector_principal_id, request.decision.inputs.context.actor_principal_id
        )
        approval = request.approval
        assert approval is not None
        wire = DocumentPublicationWrite(
            intent=intent,
            preview_receipt_id=physical.preview.receipt_id,
            preview_checksum=publication_checksum(physical.preview),
            approval_id=approval.approval_id,
            approval_subject_digest=approval.subject_digest,
            content_base64=base64.b64encode(content).decode(),
        )
        if publication_checksum(wire) != write_hash:
            raise InvalidMutation(
                "Historical publication write digest differs from actual approved bytes"
            )
        await self._evidence(
            doc.evidence_id,
            kind=PUBLICATION_RESULT_KIND,
            source=PUBLICATION_RESULT_SOURCE,
            request_id=str(doc.registration_id),
            version=doc.receipt.service_version,
            at=doc.receipt.committed_at,
            checksum=publication_checksum(doc),
            body=doc.model_dump(mode="json"),
            collector=doc.collector_principal_id,
        )
        raw = await self._artifact(
            session,
            doc.raw,
            doc.evidence_id,
            uuid5(doc.registration_id, "publication-raw-link"),
            "publication_result_raw",
            doc.collector_principal_id,
            physical.response.raw_response,
        )
        if (
            len(raw) != doc.body_bytes
            or DocumentPublicationReceipt.model_validate(decode_json(raw, max_bytes=8192))
            != doc.receipt
        ):
            raise InvalidMutation("Historical publication raw HTTP bytes differ from the receipt")
        await self._artifact(
            session,
            doc.output,
            doc.evidence_id,
            uuid5(doc.registration_id, "publication-output-link"),
            "publication_result_output",
            doc.collector_principal_id,
            assembly_bytes(doc.receipt.model_dump(mode="json")),
        )
        return HistoricalPublicationContent(
            registration_id=root.registration_id,
            kind="publication",
            verification="captured_graph_verified",
            native_result_recorded=native,
            evidence_id=doc.evidence_id,
            raw_checksum=doc.raw.checksum,
            output_checksum=doc.output.checksum,
            parameter_checksum=publication_checksum(parameters),
            approval_verification=approval_verification,
            approval_native_checksum=approval_checksum,
        )

    async def collect(self, session: AsyncSession) -> tuple[HistoricalPublicationContent, ...]:
        proofs = []
        for root in self.state.inventory.registrations:
            if root.kind not in {"publication", "publication_preview"}:
                continue
            tool = next(t for t in self.state.rows.tools if t.id == root.registration_id)
            op = next(o for o in self.state.rows.operations if o.operation_id == root.operation_id)
            request = (
                TaskPublicationPreviewRequest
                if root.kind == "publication_preview"
                else TaskAgentStepRequest
            ).model_validate(tool.snapshot)
            parameters = await self._parameters(session, root, request)
            if parameters is None:
                saved = op.external_receipt or {}
                expected: object | None
                if isinstance(request, TaskPublicationPreviewRequest):
                    expected = (
                        TaskPublicationPreviewEvidence.model_validate(saved["capture"]).reference(
                            uuid5(request.operation_id, "evidence")
                        )
                        if saved.get("capture") is not None
                        else None
                    )
                else:
                    expected = (
                        TaskPublicationResultDocument.model_validate(saved["result"]).task_receipt()
                        if saved.get("result") is not None
                        else None
                    )
                proofs.append(
                    HistoricalPublicationContent(
                        registration_id=root.registration_id,
                        kind="publication_preview"
                        if root.kind == "publication_preview"
                        else "publication",
                        verification="not_recheckable",
                        native_result_recorded=self._native_result(request, expected),
                    )
                )
            elif isinstance(request, TaskPublicationPreviewRequest):
                proofs.append(await self._preview(session, root, op, request, parameters))
            else:
                proofs.append(await self._publication(session, root, op, request, parameters))
        return tuple(proofs)

    async def recheck(self, session: AsyncSession) -> None:
        if self.native_approvals:
            await self._actions()
            reader = self.parent._native_approvals
            assert reader is not None
            for parent, request, frame, proof in self.native_approvals:
                if await reader.read_approval(parent, request, frame) != proof:
                    raise InvalidMutation("Historical native approval changed after content I/O")
        for query, original_stamp in self.watched:
            if _stamp(tuple(await session.scalars(query))) != original_stamp:
                raise InvalidMutation("Historical publication facts changed after content I/O")
        for ref, original_environment in self.environment_versions.items():
            if await self.environments.get_version(self.state.subject, ref) != original_environment:
                raise InvalidMutation(
                    "Historical publication environment changed after content I/O"
                )
        for ref, original_registry in self.registry_versions.items():
            registry = self.parent._inventory._registry
            if (
                await registry.get_object(self.state.subject, AssetKind(ref.kind), ref.object_id),
                await registry.get_version(
                    self.state.subject, AssetKind(ref.kind), ref.object_id, ref.version
                ),
            ) != original_registry:
                raise InvalidMutation("Historical publication Registry changed after content I/O")
        task = None
        for identity, original_approval in self.approvals:
            if task is None:
                task = await session.scalar(
                    select(Task)
                    .where(
                        Task.tenant_id == self.state.subject.tenant_id,
                        Task.id == self.native.task_id,
                    )
                    .execution_options(populate_existing=True)
                )
            if (
                task is None
                or await load_approval_document(session, task, identity) != original_approval
            ):
                raise InvalidMutation(
                    "Historical publication approval source changed after content I/O"
                )
        await self.reads.recheck()
        for query, original_stamp in self.watched:
            if _stamp(tuple(await session.scalars(query))) != original_stamp:
                raise InvalidMutation("Historical publication facts changed after source rechecks")
