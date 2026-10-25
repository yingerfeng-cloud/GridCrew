"""Read captured publication output under the actual current step/delivery source."""

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from uuid import uuid5

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    PlatformService,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.policy import Action
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.document_publications import (
    PUBLICATION_TOOL_BINDING,
    DocumentPublicationInput,
    DocumentPublicationReceipt,
    publication_checksum,
)
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot, assembly_bytes
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition
from gridcrew_contracts.task_agent import TaskAgentReceipt, TaskAgentStep, TaskAgentStepRequest
from gridcrew_contracts.task_publication_results import (
    PUBLICATION_RESULT_KIND,
    PUBLICATION_RESULT_SOURCE,
    TaskPublicationResultDocument,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_models import ToolCall
from gridcrew_persistence.models import (
    ArtifactEvidenceLink,
    EmployeeRelease,
    Evidence,
    Principal,
    Task,
)
from gridcrew_persistence.publication_facts import PhysicalPublicationResult, PublicationFacts
from gridcrew_persistence.publication_preview_checks import SqlPublicationPreviewChecks
from gridcrew_persistence.publication_preview_evidence import SqlPublicationPreviewEvidence
from gridcrew_persistence.selected_permissions import (
    require_current_actions,
    require_selected_permissions,
)
from gridcrew_persistence.task_agent_approval_documents import load_approval_document
from gridcrew_persistence.task_agent_steps import CheckedTaskAgentStep

type PublicationSource = Callable[[TaskAgentStepRequest], Awaitable[CheckedTaskAgentStep]]


@dataclass(frozen=True, slots=True)
class ReadPublicationResult:
    original: TaskAgentStepRequest = field(repr=False)
    document: TaskPublicationResultDocument = field(repr=False)

    @property
    def output(self) -> DocumentPublicationReceipt:
        return self.document.receipt


class SqlPublicationResultReader:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        resources: SqlPublicationPreviewChecks,
        previews: SqlPublicationPreviewEvidence,
        platform: PlatformService,
    ) -> None:
        self.sessions, self.authorization, self.resources, self.previews, self.platform = (
            sessions,
            authorization,
            resources,
            previews,
            platform,
        )
        self.artifacts, self.facts = resources.artifacts, PublicationFacts()

    async def _facts(
        self,
        session: AsyncSession,
        original: TaskAgentStepRequest,
        document: TaskPublicationResultDocument,
    ) -> PhysicalPublicationResult:
        c = original.decision.inputs.context
        physical = await self.facts.physical_result(session, original)
        if (
            physical is None
            or (
                document.registration_id,
                document.registration_operation_id,
                document.intent,
                document.lookup,
                document.write,
                document.receipt,
                document.received_at,
                document.body_bytes,
            )
            != (
                physical.tool.id,
                physical.operation.operation_id,
                physical.intent,
                physical.lookup,
                physical.write,
                physical.receipt,
                physical.response.observed_at,
                len(physical.response.raw_response),
            )
            or (
                (physical.operation.external_receipt or {}).get("result")
                != document.model_dump(mode="json")
                or physical.operation.state != "applied"
                or physical.operation.result_digest != publication_checksum(document)
            )
        ):
            raise InvalidMutation(
                "Publication result differs from its actual captured physical graph"
            )
        row = await session.get(Evidence, document.evidence_id)
        if row is None or (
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
            c.scope.tenant_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            PUBLICATION_RESULT_KIND,
            PUBLICATION_RESULT_SOURCE,
            str(document.registration_id),
            document.receipt.service_version,
            document.receipt.committed_at,
            publication_checksum(document),
            "verified",
            document.model_dump(mode="json"),
            1,
            document.collector_principal_id,
        ):
            raise InvalidMutation("Publication result Evidence provenance or scope changed")
        collector = await session.get(Principal, document.collector_principal_id)
        if collector is None or (collector.actor_type, collector.status) != ("service", "active"):
            raise InvalidMutation("Publication result collector is unavailable")
        for kind, pin in (("raw", document.raw), ("output", document.output)):
            link = await session.get(
                ArtifactEvidenceLink, uuid5(document.registration_id, f"publication-{kind}-link")
            )
            if link is None or (
                link.tenant_id,
                link.artifact_id,
                link.artifact_version,
                link.evidence_id,
                link.relation_type,
                link.status,
                link.created_by,
            ) != (
                c.scope.tenant_id,
                pin.artifact_id,
                pin.artifact_version,
                document.evidence_id,
                "publication_result_" + kind,
                "active",
                document.collector_principal_id,
            ):
                raise InvalidMutation(
                    "Publication result has no unchanged active Artifact association"
                )
        return physical

    async def _bytes(
        self,
        subject: AuthorizationSubject,
        request: TaskAgentStepRequest,
        pin: PayloadReference,
        raw: bytes,
        collector_id: object,
    ) -> None:
        c = request.decision.inputs.context
        artifact = await self.artifacts.get_artifact(subject, pin.artifact_id)
        if (
            artifact.tenant_id,
            artifact.organization_id,
            artifact.workspace_id,
            artifact.status,
        ) != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id, "active"):
            raise InvalidMutation("Publication result Artifact is outside the active Task scope")
        versions = await self.artifacts.list_versions(subject, pin.artifact_id)
        version = next((v for v in versions if v.version == pin.artifact_version), None)
        if (
            version is None
            or version.scan_status not in {"not_scanned", "clean"}
            or (
                version.checksum,
                version.size_bytes,
                version.media_type,
                version.storage_status,
                version.created_by,
            )
            != (pin.checksum, len(raw), "application/json", "available", collector_id)
        ):
            raise InvalidMutation("Publication result has no exact committed M1 version")
        loaded = await self.artifacts.download_bounded(
            subject, pin.artifact_id, pin.artifact_version, max_bytes=8192
        )
        if (loaded.checksum, loaded.size_bytes, loaded.media_type, loaded.content) != (
            pin.checksum,
            len(raw),
            "application/json",
            raw,
        ) or hashlib.sha256(loaded.content).hexdigest() != pin.checksum:
            raise InvalidMutation(
                "Publication result bytes differ from the original physical receipt"
            )

    async def _resources(
        self,
        session: AsyncSession,
        current: TaskAgentStepRequest,
        original: TaskAgentStepRequest,
        document: TaskPublicationResultDocument,
    ) -> AuthorizationSubject:
        c = current.decision.inputs.context
        if (
            c.scope.organization_id is None
            or c.scope.workspace_id is None
            or original.approval is None
        ):
            raise InvalidMutation("Publication result requires its exact approved Task workspace")
        task = await session.scalar(
            select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
        )
        principal = await session.get(Principal, c.actor_principal_id)
        if (
            task is None
            or principal is None
            or principal.actor_type not in {"service", "digital_employee"}
            or principal.status != "active"
        ):
            raise InvalidMutation(
                "Publication result requires its actual current execution identity"
            )
        subject = AuthorizationSubject(
            c.actor_principal_id,
            ActorType(principal.actor_type),
            AuthenticationMethod.TRUSTED_SYSTEM,
            c.scope.tenant_id,
            "internal:publication-result",
            str(c.correlation_id),
            c.correlation_id.hex,
        )
        workspace = await self.platform.get_workspace(subject, c.scope.workspace_id)
        if (workspace.tenant_id, workspace.organization_id, workspace.id, workspace.status) != (
            c.scope.tenant_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            "active",
        ):
            raise InvalidMutation("Publication result workspace is unavailable")
        approval, stored = await load_approval_document(
            session, task, original.approval.preparation_operation_id
        )
        if (
            stored.document_checksum,
            approval.request.decision,
            approval.subject.plan_checksum,
        ) != (
            original.approval.preparation_checksum,
            original.decision,
            original.approval.plan_checksum,
        ):
            raise InvalidMutation("Publication result differs from its protected approval source")
        _, intent = await self.resources.resources(
            session,
            approval.request,
            original.step.step_key,
            original.step.capability,
            document.intent.parameters,
            subject,
        )
        preview, _ = await self.previews.read(
            approval.request,
            original.step.step_key,
            original.step.capability,
            document.intent.parameters,
            subject,
        )
        if intent != document.intent or preview != document.preview:
            raise InvalidMutation("Publication result parameters, target or preview changed")
        release = await session.scalar(
            select(EmployeeRelease).where(
                EmployeeRelease.tenant_id == c.scope.tenant_id,
                EmployeeRelease.id == c.release.object_id,
            )
        )
        if release is None:
            raise InvalidMutation("Publication result release is unavailable")
        body = AssembledReleaseSnapshot.model_validate(release.snapshot)
        pin = body.content.data_scope_policy
        assert pin is not None
        policy = await self.resources.policies.get_version(
            subject, AssetKind.DATA_SCOPE_POLICY, pin.object_id, pin.version
        )
        definition = policy.snapshot.definition
        if not isinstance(definition, DataScopePolicyDefinition) or policy.checksum != pin.checksum:
            raise InvalidMutation("Publication result fixed data policy changed")
        scope = ResourceScope(c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
        targets = [
            (
                AuthorizationRequest(
                    Action.EXECUTION_READ.value, "workflow_execution", task.id, scope
                ),
                ResourceAttributes(task.owner_principal_id),
            )
        ]
        for output in (document.raw, document.output):
            for action in (Action.ARTIFACT_READ, Action.ARTIFACT_DOWNLOAD):
                targets.append(
                    (
                        AuthorizationRequest(action.value, "artifact", output.artifact_id, scope),
                        ResourceAttributes(status="active"),
                    )
                )
        targets.append(
            (
                AuthorizationRequest(
                    Action.EVIDENCE_READ.value, "evidence", document.evidence_id, scope
                ),
                ResourceAttributes(status="verified"),
            )
        )
        for target, attrs in targets:
            for refs in (body.content.permission_policies, definition.permission_policies):
                await require_selected_permissions(
                    session, self.authorization, subject, refs, target, attrs
                )
        await require_current_actions(self.authorization, subject, tuple(targets))
        return subject

    async def read(
        self,
        current: TaskAgentStepRequest,
        receipt: TaskAgentReceipt,
        source: PublicationSource,
    ) -> ReadPublicationResult:
        current = TaskAgentStepRequest.model_validate(current.model_dump())
        receipt = TaskAgentReceipt.model_validate(receipt.model_dump())
        checked = await source(current)
        c = current.decision.inputs.context
        async with self.sessions() as session:
            tool = await session.scalar(
                select(ToolCall).where(
                    ToolCall.tenant_id == c.scope.tenant_id,
                    ToolCall.task_id == c.owner_id,
                    ToolCall.id == receipt.execution_id,
                )
            )
            if tool is None:
                raise InvalidMutation("Publication receipt has no actual ToolCall execution")
            original = TaskAgentStepRequest.model_validate(tool.snapshot)
            step = next(
                (
                    s
                    for s in checked.decision.steps
                    if s.proposal.step_key == original.step.step_key
                ),
                None,
            )
            if step is None or (
                original.decision != current.decision
                or original.approval != current.approval
                or original.step
                != TaskAgentStep(
                    step_key=step.proposal.step_key,
                    capability=step.proposal.capability,
                    depends_on=step.proposal.depends_on,
                    tool_operations=step.contract.tool_operations,
                )
                or step.contract.binding.binding_id != PUBLICATION_TOOL_BINDING
                or step.contract.effect != "write"
                or step.contract.input_type is not DocumentPublicationInput
            ):
                raise InvalidMutation(
                    "Publication output belongs to a different actual approved plan"
                )
            operation, _ = await self.facts._rows(session, original)
            if operation is None:
                raise InvalidMutation("Publication result operation is unavailable")
            document = TaskPublicationResultDocument.model_validate(
                (operation.external_receipt or {}).get("result")
            )
            if receipt != document.task_receipt():
                raise InvalidMutation("Publication receipt differs from its real captured result")
            physical = await self._facts(session, original, document)
            subject = await self._resources(session, current, original, document)
        await self._bytes(
            subject,
            original,
            document.raw,
            physical.response.raw_response,
            document.collector_principal_id,
        )
        if (
            DocumentPublicationReceipt.model_validate(
                decode_json(physical.response.raw_response, max_bytes=8192)
            )
            != document.receipt
        ):
            raise InvalidMutation("Publication original HTTP bytes no longer match the receipt")
        await self._bytes(
            subject,
            original,
            document.output,
            assembly_bytes(document.receipt.model_dump(mode="json")),
            document.collector_principal_id,
        )
        if await source(current) != checked:
            raise InvalidMutation("Publication current source changed during result reads")
        async with self.sessions() as session:
            await self._resources(session, current, original, document)
            if await self._facts(session, original, document) != physical:
                raise InvalidMutation("Publication physical result changed during Artifact reads")
        return ReadPublicationResult(original, document)
