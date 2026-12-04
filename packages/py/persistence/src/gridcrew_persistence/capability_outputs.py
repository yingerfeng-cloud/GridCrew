"""Read actual immutable result/attempt/Evidence/Artifact graphs for one pending Task step.

No caller output model is accepted. This module does not produce a result or dispatch a tool.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast
from uuid import UUID, uuid5

if TYPE_CHECKING:
    from gridcrew_persistence.capability_call_checks import SqlCapabilityCallChecks

from gridcrew_application import (
    ArtifactService,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.agent_decisions import AgentCapabilityContract
from gridcrew_application.artifacts import ArtifactVersionRecord
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.delivery_review import review_delivery
from gridcrew_application.document_facts import extract_document_facts
from gridcrew_application.file_inspection_v2 import verify_file_v2
from gridcrew_application.file_inspection_v3 import verify_file_v3
from gridcrew_application.platform_skills import cite_document, verify_file
from gridcrew_application.policy import Action
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.source_observations import require_delivered_observations
from gridcrew_contracts.assembly import AssetVersionContract, FrozenContract
from gridcrew_contracts.capability_results import (
    CAPABILITY_RESULT_KIND,
    CAPABILITY_RESULT_SOURCE,
    CapabilityResultDocument,
)
from gridcrew_contracts.delivery_review import (
    DELIVERY_REVIEW_SKILL_BINDING,
    DeliveryReviewInput,
    DeliveryReviewOutput,
)
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.document_facts import DocumentFactsInput, DocumentFactsOutput
from gridcrew_contracts.document_publications import PUBLICATION_TOOL_BINDING
from gridcrew_contracts.document_tool_dispatches import (
    DOCUMENT_TOOL_BINDING,
    DocumentToolDispatchDocument,
)
from gridcrew_contracts.document_transport import DocumentTransportDocument
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot, assembly_bytes
from gridcrew_contracts.file_inspection_v2 import (
    FILE_SKILL_BINDING_V2,
    FILE_TOOL_BINDING_V2,
    FileInspectionOutputV2,
    FileVerificationOutputV2,
)
from gridcrew_contracts.file_inspection_v3 import (
    FILE_SKILL_BINDING_V3,
    FILE_TOOL_BINDING_V3,
    FileInspectionInputV3,
    FileInspectionOutputV3,
    FileVerificationOutputV3,
)
from gridcrew_contracts.file_tool_dispatches import FILE_TOOL_BINDING, FileToolDispatchDocument
from gridcrew_contracts.file_tool_dispatches_v2 import FileToolDispatchDocumentV2
from gridcrew_contracts.file_tool_dispatches_v3 import FileToolDispatchDocumentV3
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.platform_skills import (
    DocumentCitationInput,
    DocumentCitationOutput,
    FileInspectionInput,
    FileInspectionOutput,
    FileVerificationOutput,
)
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    TaskAgentNativeAttempt,
    TaskAgentNestedToolRequest,
    TaskAgentReceipt,
    TaskAgentStep,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_domain.assembly import AssetKind, payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.document_tool_dispatch_models import DocumentToolDispatchRecord
from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from gridcrew_persistence.file_content_v2 import RecordedFileToolV2, recheck_file_output_v2
from gridcrew_persistence.file_content_v3 import RecordedFileToolV3, recheck_file_output_v3
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.models import (
    ActivityOperation,
    ArtifactEvidenceLink,
    EmployeeRelease,
    Task,
)
from gridcrew_persistence.publication_result_reader import (
    PublicationSource,
    ReadPublicationResult,
    SqlPublicationResultReader,
)
from gridcrew_persistence.selected_permissions import (
    require_current_actions,
    require_selected_permission_sets,
)
from gridcrew_persistence.task_agent_delivery import SqlTaskAgentDeliveryReader
from gridcrew_persistence.task_agent_steps import (
    CheckedTaskAgentStep,
    TaskAgentStepSourceRead,
    _BracketedStepRead,
)


def require_nested_skill_attempt(
    parent_attempt: SkillAttempt | None,
    *,
    tenant_id: UUID,
    registration_id: UUID,
    task_id: UUID,
    actor_principal_id: UUID,
    native_attempt: TaskAgentNativeAttempt,
    request_checksum: str,
) -> None:
    """Bind a reused Tool to its own original Skill admission, not a later retry."""
    native = native_attempt.model_dump(mode="json")
    checksum = payload_checksum(native)
    if (
        native_attempt.request_checksum != request_checksum
        or parent_attempt is None
        or (
            parent_attempt.tenant_id,
            parent_attempt.id,
            parent_attempt.registration_id,
            parent_attempt.task_id,
            parent_attempt.snapshot,
            parent_attempt.checksum,
            parent_attempt.admitted_by,
        )
        != (
            tenant_id,
            uuid5(registration_id, checksum),
            registration_id,
            task_id,
            native,
            checksum,
            actor_principal_id,
        )
    ):
        raise InvalidMutation("Nested result has no exact admitted Skill parent attempt")


class _RecordedTool:
    def __init__(self, parameters: FrozenContract, output: FrozenContract) -> None:
        self.parameters, self.output = parameters, output

    async def inspect_file(self, request: FileInspectionInput) -> FileInspectionOutput:
        if request != self.parameters or not isinstance(self.output, FileInspectionOutput):
            raise InvalidMutation("Stored File Skill children differ from the actual Tool contract")
        return self.output

    async def read_document(self, request: DocumentReadInput) -> DocumentReadOutput:
        if request != self.parameters or not isinstance(self.output, DocumentReadOutput):
            raise InvalidMutation("Stored citation children differ from the actual Tool contract")
        return self.output


@dataclass(frozen=True, slots=True)
class CheckedCapabilityOutputs:
    """One completed graph read, including both source and final authority checks."""

    source: CheckedTaskAgentStep = field(repr=False)
    values: dict[str, FrozenContract] = field(repr=False)


@dataclass
class _Read:
    request: TaskAgentStepRequest
    source: CheckedTaskAgentStep
    release: AssembledReleaseSnapshot
    subject: AuthorizationSubject
    scope: ResourceScope
    groups: tuple[tuple[AssetVersionContract, ...], ...]
    definition: DataScopePolicyDefinition
    targets: list[tuple[AuthorizationRequest, ResourceAttributes]]
    active: set[UUID]
    source_read: PublicationSource
    proofs: list[tuple[UUID, UUID, CapabilityResultDocument]] = field(default_factory=list)
    documents: list[DocumentToolDispatchDocument] = field(default_factory=list)
    count: int = 0
    publications: list[tuple[TaskAgentReceipt, ReadPublicationResult]] = field(default_factory=list)

    def check_current_dependencies(self, original: TaskAgentStepRequest) -> None:
        if original.step.step_key == self.request.step.step_key and set(
            original.dependencies
        ) != set(self.request.dependencies):
            raise InvalidMutation("Current result dependencies differ from its registered receipts")


@dataclass
class _ResultReadScope:
    """One read-only result validation; cannot survive a publication or send."""

    source: _BracketedStepRead
    outputs: SqlTaskCapabilityOutputs
    request: TaskAgentStepRequest
    require_binding: Callable[[], None]
    states: list[_Read] = field(default_factory=list)

    async def read(self, request: TaskAgentStepRequest) -> CheckedTaskAgentStep:
        return await self.source.read(request)

    async def finish(self, refresh: Callable[[], Awaitable[None]]) -> None:
        async def final() -> None:
            self.require_binding()
            await self.outputs.recheck_read_states(self.states)
            # Metadata and the complete source proof can suspend. Check the
            # actual pending native step again before the final resource checks.
            await self.source.read(self.request)
            await refresh()
            self.require_binding()

        await self.source.finish(final)


class SqlTaskCapabilityOutputs:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        registrations: SqlCapabilityRegistrations,
        registry: RegistryService,
        policies: RuntimePolicyService,
        artifacts: ArtifactService,
        contracts: Sequence[AgentCapabilityContract],
        *,
        environments: ConnectorEnvironmentService | None = None,
        delivery: SqlTaskAgentDeliveryReader | None = None,
        publications: SqlPublicationResultReader | None = None,
    ) -> None:
        self._sessions, self._registrations, self._registry, self._policies, self._artifacts = (
            sessions,
            registrations,
            registry,
            policies,
            artifacts,
        )
        self._contracts = {(c.binding.kind, c.binding.binding_id): c for c in contracts}
        self._environments = environments
        self._delivery = delivery
        self._publications = publications
        if len(self._contracts) != len(contracts):
            raise ValueError("Capability result output catalog must be unambiguous")

    def with_delivery(self, delivery: SqlTaskAgentDeliveryReader) -> SqlTaskCapabilityOutputs:
        """Use a request-local delivery reader without altering the shared output catalog."""
        return SqlTaskCapabilityOutputs(
            self._sessions,
            self._registrations,
            self._registry,
            self._policies,
            self._artifacts,
            tuple(self._contracts.values()),
            environments=self._environments,
            delivery=delivery,
            publications=self._publications,
        )

    async def _policy(
        self, session: AsyncSession, request: TaskAgentStepRequest, subject: AuthorizationSubject
    ) -> tuple[AssembledReleaseSnapshot, DataScopePolicyDefinition, VersionedObjectRecord]:
        c = request.decision.inputs.context
        release = await session.scalar(
            select(EmployeeRelease).where(
                EmployeeRelease.tenant_id == c.scope.tenant_id,
                EmployeeRelease.id == c.release.object_id,
            )
        )
        if release is None or (
            release.status,
            release.source_kind,
            release.checksum,
            payload_checksum(release.snapshot),
        ) != ("executable", "assembly", c.release.checksum, c.release.checksum):
            raise InvalidMutation("Output read requires the exact active assembled release")
        snapshot = AssembledReleaseSnapshot.model_validate(release.snapshot)
        if (
            snapshot.scope != c.release.scope
            or release.release_version != c.release.version
            or snapshot.release_version != c.release.version
        ):
            raise InvalidMutation("Output release scope differs")
        pin = snapshot.content.data_scope_policy
        assert pin is not None
        obj = await self._policies.get_object(subject, AssetKind.DATA_SCOPE_POLICY, pin.object_id)
        version = await self._policies.get_version(
            subject, AssetKind.DATA_SCOPE_POLICY, pin.object_id, pin.version
        )
        definition = version.snapshot.definition
        if (
            obj.status != "active"
            or (
                version.snapshot.kind,
                version.snapshot.scope,
                version.snapshot.object_id,
                version.snapshot.version,
                version.checksum,
                payload_checksum(version.snapshot.model_dump(mode="json")),
            )
            != (pin.kind, pin.scope, pin.object_id, pin.version, pin.checksum, pin.checksum)
            or not isinstance(definition, DataScopePolicyDefinition)
            or (definition.workspace_ids and c.scope.workspace_id not in definition.workspace_ids)
        ):
            raise InvalidMutation("Output data policy is unavailable or outside the Task workspace")
        return snapshot, definition, obj

    async def _actions(
        self,
        session: AsyncSession,
        state: _Read,
        requests: tuple[tuple[AuthorizationRequest, ResourceAttributes], ...],
    ) -> None:
        if not requests:
            return
        await require_selected_permission_sets(
            session, self._registrations._authorization, state.subject, state.groups, requests
        )
        state.targets.extend(requests)

    async def _output_metadata(
        self, state: _Read, doc: CapabilityResultDocument
    ) -> ArtifactVersionRecord:
        c = state.request.decision.inputs.context
        artifact = await self._artifacts.get_artifact(state.subject, doc.output.artifact_id)
        if (
            artifact.id,
            artifact.tenant_id,
            artifact.organization_id,
            artifact.workspace_id,
            artifact.status,
        ) != (
            doc.output.artifact_id,
            c.scope.tenant_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            "active",
        ):
            raise InvalidMutation("Output Artifact is outside the active Task scope")
        versions = await self._artifacts.list_versions(state.subject, artifact.id)
        version = next((v for v in versions if v.version == doc.output.artifact_version), None)
        if (
            version is None
            or version.scan_status not in {"not_scanned", "clean"}
            or (version.checksum, version.media_type, version.storage_status)
            != (doc.output.checksum, "application/json", "available")
            or not 0 < version.size_bytes <= 131072
        ):
            raise InvalidMutation(
                "Output version is unavailable or differs from its immutable reference"
            )
        return version

    async def _document_environment(
        self, session: AsyncSession, state: _Read, sent: DocumentToolDispatchDocument
    ) -> None:
        if self._environments is None:
            raise InvalidMutation(
                "Document result requires current enrolled environment verification"
            )
        if sent.environment not in state.release.content.environments:
            raise InvalidMutation(
                "Document result environment is outside its actual pinned Release"
            )
        environment, connector = await self._environments.get_version_with_connector(
            state.subject, sent.environment, writing=True
        )
        if (
            environment.reference != sent.environment
            or environment.object.status != "active"
            or connector.status != "active"
            or (
                environment.snapshot.definition.connector,
                environment.snapshot.definition.target,
                environment.snapshot.definition.target_checksum,
            )
            != (
                sent.connector,
                sent.target,
                sent.target_checksum,
            )
        ):
            raise InvalidMutation(
                "Document result current environment, target or Connector differs"
            )
        await self._actions(
            session,
            state,
            tuple(
                (
                    AuthorizationRequest(
                        Action.CONNECTOR_READ.value,
                        obj.kind.value,
                        obj.id,
                        ResourceScope(obj.tenant_id, obj.organization_id, obj.workspace_id),
                    ),
                    ResourceAttributes(obj.owner_principal_id, obj.status),
                )
                for obj in (environment.object, connector)
            ),
        )

    async def _document_transport(
        self,
        session: AsyncSession,
        state: _Read,
        row: ToolCallResult,
        doc: CapabilityResultDocument,
        parameters: DocumentReadInput,
        output: DocumentReadOutput,
    ) -> None:
        c = state.request.decision.inputs.context
        dispatch = await session.scalar(
            select(DocumentToolDispatchRecord).where(
                DocumentToolDispatchRecord.tenant_id == c.scope.tenant_id,
                DocumentToolDispatchRecord.attempt_id == doc.attempt_id,
            )
        )
        record = await session.scalar(
            select(DocumentTransportRecord).where(
                DocumentTransportRecord.tenant_id == c.scope.tenant_id,
                DocumentTransportRecord.attempt_id == doc.attempt_id,
            )
        )
        if dispatch is None or record is None:
            raise InvalidMutation("Document result has no real dispatch and HTTP observation proof")
        sent = DocumentToolDispatchDocument.model_validate(dispatch.body)
        proof = DocumentTransportDocument.model_validate(record.body)
        if assembly_bytes(dispatch.body) != assembly_bytes(sent.model_dump(mode="json")) or (
            dispatch.id,
            dispatch.registration_id,
            dispatch.attempt_id,
            dispatch.task_id,
            dispatch.checksum,
            dispatch.created_by,
            dispatch.created_at,
            sent.registration_id,
            sent.attempt_id,
            sent.task_id,
            sent.actor_principal_id,
            sent.capability,
            sent.native_attempt,
            sent.request_checksum,
            sent.release_checksum,
            sent.parameter_checksum,
            sent.parameters,
            sent.implementation_digest,
            sent.output_schema_checksum,
        ) != (
            uuid5(doc.attempt_id, "dispatch"),
            row.registration_id,
            doc.attempt_id,
            c.owner_id,
            payload_checksum(dispatch.body),
            c.actor_principal_id,
            sent.dispatched_at,
            row.registration_id,
            doc.attempt_id,
            c.owner_id,
            c.actor_principal_id,
            doc.capability,
            doc.native_attempt,
            doc.request_checksum,
            c.release.checksum,
            doc.parameter_checksum,
            parameters,
            doc.implementation_digest,
            doc.output_schema_checksum,
        ):
            raise InvalidMutation("Document result differs from its original dispatch")
        if (
            assembly_bytes(record.body) != assembly_bytes(proof.model_dump(mode="json"))
            or (
                record.id,
                record.result_id,
                record.dispatch_id,
                record.registration_id,
                record.attempt_id,
                record.task_id,
                record.evidence_id,
                record.raw_artifact_id,
                record.raw_artifact_version,
                record.raw_checksum,
                record.raw_link_id,
                record.checksum,
                record.created_by,
                record.created_at,
                proof.result_id,
                proof.dispatch_id,
                proof.registration_id,
                proof.attempt_id,
                proof.task_id,
                proof.evidence_id,
                proof.dispatch_checksum,
                proof.output_checksum,
                proof.server_receipt_id,
                proof.operation_key,
                proof.collector_principal_id,
                proof.observed_at,
            )
            != (
                uuid5(doc.attempt_id, "document-transport"),
                row.id,
                dispatch.id,
                row.registration_id,
                doc.attempt_id,
                c.owner_id,
                row.evidence_id,
                proof.raw.artifact_id,
                proof.raw.artifact_version,
                proof.raw.checksum,
                proof.raw_link_id,
                payload_checksum(record.body),
                doc.collector_principal_id,
                doc.recorded_at,
                row.id,
                dispatch.id,
                row.registration_id,
                doc.attempt_id,
                c.owner_id,
                row.evidence_id,
                dispatch.checksum,
                doc.output.checksum,
                output.receipt_id,
                sent.operation_key,
                doc.collector_principal_id,
                doc.recorded_at,
            )
            or doc.recorded_at < sent.dispatched_at
        ):
            raise InvalidMutation("Document HTTP proof identities or original response differ")
        await self._document_environment(session, state, sent)
        link = await session.scalar(
            select(ArtifactEvidenceLink).where(
                ArtifactEvidenceLink.tenant_id == c.scope.tenant_id,
                ArtifactEvidenceLink.id == proof.raw_link_id,
            )
        )
        if link is None or (
            link.artifact_id,
            link.artifact_version,
            link.evidence_id,
            link.relation_type,
            link.status,
            link.created_by,
        ) != (
            proof.raw.artifact_id,
            proof.raw.artifact_version,
            row.evidence_id,
            "supports",
            "active",
            doc.collector_principal_id,
        ):
            raise InvalidMutation("Document raw response association is unavailable")
        raw_doc = doc.model_copy(update={"output": proof.raw})
        metadata = await self._output_metadata(state, raw_doc)
        if (
            metadata.size_bytes != proof.raw_size_bytes
            or metadata.created_by != doc.collector_principal_id
        ):
            raise InvalidMutation("Document original HTTP version differs from its observed bytes")
        await self._actions(
            session,
            state,
            tuple(
                (
                    AuthorizationRequest(
                        action.value, "artifact", proof.raw.artifact_id, state.scope
                    ),
                    ResourceAttributes(status="active"),
                )
                for action in (Action.ARTIFACT_READ, Action.ARTIFACT_DOWNLOAD)
            ),
        )
        raw = await self._artifacts.download_bounded(
            state.subject, proof.raw.artifact_id, proof.raw.artifact_version, max_bytes=98304
        )
        try:
            decode_json(raw.content, max_bytes=98304)
            wire = DocumentReadOutput.model_validate_json(raw.content, strict=True)
        except ValueError:
            raise InvalidMutation(
                "Document raw response violates its actual transport contract"
            ) from None
        try:
            content = base64.b64decode(wire.content_base64, validate=True)
        except (ValueError, binascii.Error):
            raise InvalidMutation("Document original content encoding differs") from None
        if (
            (
                raw.checksum,
                raw.size_bytes,
                raw.media_type,
                len(raw.content),
                hashlib.sha256(raw.content).hexdigest(),
                wire,
            )
            != (
                proof.raw.checksum,
                proof.raw_size_bytes,
                "application/json",
                proof.raw_size_bytes,
                proof.raw.checksum,
                output,
            )
            or (
                wire.request_key,
                wire.document_key,
                wire.document_version,
                wire.checksum,
                wire.size_bytes,
            )
            != (
                sent.operation_key,
                parameters.document_key,
                parameters.document_version,
                parameters.expected_checksum,
                len(content),
            )
            or hashlib.sha256(content).hexdigest() != parameters.expected_checksum
        ):
            raise InvalidMutation("Document original HTTP bytes, receipt or content SHA differs")
        state.proofs.append((proof.raw_link_id, row.evidence_id, raw_doc))
        state.documents.append(sent)

    async def read(self, request: TaskAgentStepRequest) -> dict[str, FrozenContract]:
        return await self._read(request)

    async def checked_read(
        self,
        request: TaskAgentStepRequest,
        *,
        _source: TaskAgentStepSourceRead | None = None,
        _states: list[_Read] | None = None,
    ) -> CheckedCapabilityOutputs:
        return await self._checked_read(request, _source=_source, _states=_states)

    async def recheck_read_states(self, states: list[_Read]) -> None:
        """Refresh graph metadata and final IAM after the caller's complete source I/O."""
        if not states:
            return
        async with self._sessions() as session:
            for state in states:
                await self._recheck_state(session, state)
            await require_current_actions(
                self._registrations._authorization,
                states[-1].subject,
                tuple(dict.fromkeys(target for state in states for target in state.targets)),
            )

    async def read_result(
        self,
        request: TaskAgentStepRequest | TaskAgentNestedToolRequest,
        receipt: TaskAgentReceipt,
        *,
        _source: TaskAgentStepSourceRead | None = None,
        _states: list[_Read] | None = None,
    ) -> FrozenContract:
        """Reauthorize an existing fact for this exact current step; never execute it again."""
        nested = request if isinstance(request, TaskAgentNestedToolRequest) else None
        parent = nested.parent if nested is not None else cast(TaskAgentStepRequest, request)
        ref = nested.tool if nested is not None else parent.step.capability
        receipt = TaskAgentReceipt.model_validate(receipt.model_dump())
        if (receipt.step_key, receipt.capability) != (parent.step.step_key, ref):
            raise InvalidMutation(
                "Current result receipt differs from the exact pending capability"
            )
        values = await self._read(parent, (receipt, nested), _source=_source, _states=_states)
        return values[parent.step.step_key]

    @asynccontextmanager
    async def _validation_scope(
        self,
        request: TaskAgentStepRequest,
        checks: SqlCapabilityCallChecks,
        owner_binding: Callable[[], None],
    ) -> AsyncIterator[_ResultReadScope | None]:
        """Share semantics only inside one explicitly finished, read-only validation."""
        reader, check_outputs = checks._registrations._source, checks._outputs
        if (
            request.approval is not None
            or self._registrations._source is not reader
            or checks._nested._registrations._source is not reader
            or (check_outputs is not None and check_outputs is not self)
        ):
            yield None
            return

        def require_binding() -> None:
            owner_binding()
            if (
                self._registrations._source is not reader
                or checks._registrations._source is not reader
                or checks._nested._registrations._source is not reader
                or checks._outputs is not check_outputs
            ):
                raise InvalidMutation("Result validation source binding changed during read")

        async def authorize(exact: TaskAgentStepRequest) -> None:
            require_binding()
            async with self._sessions() as session:
                await checks._registrations._authorize(session, exact)
            require_binding()

        async with reader.bracketed_read(request, authorize) as source:
            yield _ResultReadScope(source, self, request, require_binding)

    async def read_delivery(self, request: TaskAgentDeliveryRequest) -> dict[str, FrozenContract]:
        """Reauthorize the entire completed plan under its own live delivery proof."""
        request = TaskAgentDeliveryRequest.model_validate(request.model_dump())
        reader = self._delivery
        if reader is None:
            raise InvalidMutation(
                "Complete result reads require actual native delivery verification"
            )
        original = await reader.read_execution(request)
        receipts = {r.step_key: r for r in request.receipts}
        states: list[_Read] = []
        result = {}

        async def source(step: TaskAgentStepRequest) -> CheckedTaskAgentStep:
            return await reader.current_step(request, step, original)

        for step in request.plan.steps:
            own = TaskAgentStepRequest(
                decision=request.decision,
                step=step,
                dependencies=tuple(receipts[k] for k in sorted(step.depends_on)),
                approval=request.approval,
            )
            values = await self._read(
                own, (receipts[step.step_key], None), _source=source, _states=states
            )
            result[step.step_key] = values[step.step_key]
        if await reader.read_execution(request) != original:
            raise InvalidMutation("Complete delivery source changed during its result reads")
        await self.recheck_read_states(states)
        requirements = original[1].requirements
        if requirements is not None:
            require_delivered_observations(requirements, request.decision.inputs, result)
        return result

    async def _read(
        self,
        request: TaskAgentStepRequest,
        current: tuple[TaskAgentReceipt, TaskAgentNestedToolRequest | None] | None = None,
        *,
        _source: Callable[[TaskAgentStepRequest], Awaitable[CheckedTaskAgentStep]] | None = None,
        _states: list[_Read] | None = None,
    ) -> dict[str, FrozenContract]:
        return (await self._checked_read(request, current, _source=_source, _states=_states)).values

    async def _checked_read(
        self,
        request: TaskAgentStepRequest,
        current: tuple[TaskAgentReceipt, TaskAgentNestedToolRequest | None] | None = None,
        *,
        _source: Callable[[TaskAgentStepRequest], Awaitable[CheckedTaskAgentStep]] | None = None,
        _states: list[_Read] | None = None,
    ) -> CheckedCapabilityOutputs:
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        async with self._sessions() as session:
            context = await self._registrations._authorize(session, request)
        source_read = _source or self._registrations._source.read
        source = await source_read(request)
        c = request.decision.inputs.context
        subject = AuthorizationSubject(
            context.principal_id,
            context.actor_type,
            context.authentication_method,
            context.tenant_id,
            f"capability-output:{capability_operation_id(request)}",
            str(c.correlation_id),
            c.correlation_id.hex,
        )
        async with self._sessions() as session:
            release, definition, _ = await self._policy(session, request, subject)
            pin = release.content.data_scope_policy
            assert pin is not None
            state = _Read(
                request,
                source,
                release,
                subject,
                ResourceScope(c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id),
                (release.content.permission_policies, definition.permission_policies),
                definition,
                [],
                set(),
                source_read,
            )
            task = await session.scalar(
                select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            )
            if task is None:
                raise InvalidMutation("Output Task is unavailable")
            await self._actions(
                session,
                state,
                (
                    (
                        AuthorizationRequest(
                            Action.EXECUTION_READ.value, "workflow_execution", task.id, state.scope
                        ),
                        ResourceAttributes(task.owner_principal_id),
                    ),
                ),
            )
            outputs = {}
            if current is None:
                for receipt in request.dependencies:
                    model = SkillRunResult if receipt.capability.kind == "skill" else ToolCallResult
                    _, output = await self._one(
                        session, state, model, receipt.execution_id, receipt=receipt
                    )
                    outputs[receipt.step_key] = output
            else:
                # Reading the result walks the exact dependencies of its stored registration.
                own, nested = current
                model = SkillRunResult if own.capability.kind == "skill" else ToolCallResult
                _, output = await self._one(
                    session,
                    state,
                    model,
                    own.execution_id,
                    receipt=own,
                    parent=None
                    if nested is None
                    else (uuid5(capability_operation_id(request), "registration"), request),
                )
                outputs[request.step.step_key] = output
            if await source_read(request) != source:
                raise InvalidMutation("Output source changed during read")
            await self._recheck_state(session, state)
            await require_current_actions(
                self._registrations._authorization, subject, tuple(dict.fromkeys(state.targets))
            )
            if _states is not None:
                _states.append(state)
        return CheckedCapabilityOutputs(source, outputs)

    async def _recheck_state(self, session: AsyncSession, state: _Read) -> None:
        request, subject = state.request, state.subject
        c = request.decision.inputs.context
        release = state.release
        definition = state.definition
        pin = release.content.data_scope_policy
        assert pin is not None
        latest = await self._policy(session, request, subject)
        if latest[:2] != (release, definition):
            raise InvalidMutation("Output policy changed during read")
        for link_id, evidence_id, doc in state.proofs:
            link = await session.scalar(
                select(ArtifactEvidenceLink).where(
                    ArtifactEvidenceLink.tenant_id == c.scope.tenant_id,
                    ArtifactEvidenceLink.id == link_id,
                )
            )
            if link is None or (
                link.artifact_id,
                link.artifact_version,
                link.evidence_id,
                link.status,
            ) != (doc.output.artifact_id, doc.output.artifact_version, evidence_id, "active"):
                raise InvalidMutation("Output link was revoked during read")
            await self._output_metadata(state, doc)
        # Each HTTP receipt was checked against its own bytes. Refresh each distinct
        # connector binding once for this subject, inside this final read fence.
        bindings = {
            (sent.environment, sent.connector, sent.target, sent.target_checksum): sent
            for sent in state.documents
        }
        for sent in bindings.values():
            await self._document_environment(session, state, sent)
        for receipt, original in state.publications:
            if (
                self._publications is None
                or await self._publications.read(state.request, receipt, state.source_read)
                != original
            ):
                raise InvalidMutation("Publication result changed during complete graph reads")
        # Immutable policy bodies are verified; use one last actor for all reads.
        for group in state.groups:
            for ref in group:
                state.targets.append(
                    (
                        AuthorizationRequest(
                            Action.POLICY_READ.value,
                            "permission_policy",
                            ref.object_id,
                            ResourceScope(subject.tenant_id),
                        ),
                        ResourceAttributes(),
                    )
                )
        state.targets.append(
            (
                AuthorizationRequest(
                    Action.DATA_SCOPE_POLICY_READ.value,
                    "data_scope_policy",
                    pin.object_id,
                    ResourceScope(
                        pin.scope.tenant_id, pin.scope.organization_id, pin.scope.workspace_id
                    ),
                ),
                ResourceAttributes(latest[2].owner_principal_id, latest[2].status),
            )
        )

    async def _one(
        self,
        session: AsyncSession,
        state: _Read,
        model: type[SkillRunResult] | type[ToolCallResult],
        identity: UUID,
        *,
        receipt: TaskAgentReceipt | None = None,
        parent: tuple[UUID, TaskAgentStepRequest] | None = None,
    ) -> tuple[FrozenContract, FrozenContract]:
        state.count += 1
        if identity in state.active or state.count > 64:
            raise InvalidMutation("Capability output graph is cyclic or exceeds its bound")
        state.active.add(identity)
        try:
            return await self._value(
                session, state, model, identity, receipt=receipt, parent=parent
            )
        finally:
            state.active.remove(identity)

    async def _value(
        self,
        session: AsyncSession,
        state: _Read,
        model: type[SkillRunResult] | type[ToolCallResult],
        identity: UUID,
        *,
        receipt: TaskAgentReceipt | None,
        parent: tuple[UUID, TaskAgentStepRequest] | None,
    ) -> tuple[FrozenContract, FrozenContract]:
        c = state.request.decision.inputs.context
        publication = next(
            (
                s
                for s in state.source.decision.steps
                if receipt is not None
                and s.proposal.step_key == receipt.step_key
                and s.contract.binding.binding_id == PUBLICATION_TOOL_BINDING
            ),
            None,
        )
        if publication is not None and model is ToolCallResult and parent is None:
            if self._publications is None or receipt is None:
                raise InvalidMutation(
                    "Publication output requires its actual protected result reader"
                )
            result = await self._publications.read(state.request, receipt, state.source_read)
            state.check_current_dependencies(result.original)
            for dependency in result.original.dependencies:
                previous_model = (
                    SkillRunResult if dependency.capability.kind == "skill" else ToolCallResult
                )
                await self._one(
                    session, state, previous_model, dependency.execution_id, receipt=dependency
                )
            state.publications.append((receipt, result))
            return result.document.intent.parameters, result.output
        row = cast(
            SkillRunResult | ToolCallResult | None,
            await session.scalar(
                select(model).where(model.tenant_id == c.scope.tenant_id, model.id == identity)
            ),
        )
        if row is None:
            raise InvalidMutation("Prior capability has no actual persistent result")
        doc = CapabilityResultDocument.model_validate(row.body)
        root_type = SkillRun if model is SkillRunResult else ToolCall
        attempt_type = SkillAttempt if model is SkillRunResult else ToolCallAttempt
        root = cast(
            SkillRun | ToolCall | None,
            await session.scalar(
                select(root_type).where(
                    root_type.tenant_id == c.scope.tenant_id, root_type.id == row.registration_id
                )
            ),
        )
        attempt = cast(
            SkillAttempt | ToolCallAttempt | None,
            await session.scalar(
                select(attempt_type).where(
                    attempt_type.tenant_id == c.scope.tenant_id, attempt_type.id == row.attempt_id
                )
            ),
        )
        if root is None or attempt is None:
            raise InvalidMutation("Output has no concrete registration or admitted attempt")
        if isinstance(root, ToolCall) and root.parent_skill_run_id is not None:
            nested = TaskAgentNestedToolRequest.model_validate(root.snapshot)
            if parent is None or (root.parent_skill_run_id, nested.parent) != parent:
                raise InvalidMutation("Nested Tool result cannot impersonate a top-level result")
            original, ref = nested.parent, nested.tool
            operation_id, request_hash = (
                nested_tool_operation_id(nested),
                nested_tool_request_hash(nested),
            )
            expected_snapshot = nested.model_dump(mode="json")
        else:
            if parent is not None:
                raise InvalidMutation("Skill child must be its actual nested Tool result")
            original = TaskAgentStepRequest.model_validate(root.snapshot)
            ref = original.step.capability
            operation_id, request_hash = (
                capability_operation_id(original),
                capability_request_hash(original),
            )
            expected_snapshot = original.model_dump(mode="json")
        state.check_current_dependencies(original)
        step = next(
            (
                s
                for s in state.source.decision.steps
                if s.proposal.step_key == original.step.step_key
            ),
            None,
        )
        if (
            step is None
            or original.decision != state.request.decision
            or original.step
            != TaskAgentStep(
                step_key=step.proposal.step_key,
                capability=step.proposal.capability,
                depends_on=step.proposal.depends_on,
                tool_operations=step.contract.tool_operations,
            )
        ):
            raise InvalidMutation(
                "Result belongs to another original decision, input or planned step"
            )
        node = next(
            (n for n in state.release.dependency_manifest.nodes if n.descriptor.reference == ref),
            None,
        )
        contract = (
            None
            if node is None
            else self._contracts.get((AssetKind(ref.kind), node.descriptor.binding_id or ""))
        )
        if (
            node is None
            or contract is None
            or contract.effect != "read"
            or (
                contract.binding.implementation_digest,
                contract.binding.input_schema_checksum,
                contract.binding.output_schema_checksum,
            )
            != (
                node.descriptor.implementation_digest,
                node.descriptor.input_schema_checksum,
                node.descriptor.output_schema_checksum,
            )
        ):
            raise InvalidMutation("Result differs from the pinned typed read-only handler")
        if parent is not None:
            parent_node = next(
                n
                for n in state.release.dependency_manifest.nodes
                if n.descriptor.reference == original.step.capability
            )
            if node.descriptor not in parent_node.dependencies:
                raise InvalidMutation("Result Tool is outside its actual Skill dependency")
        if isinstance(root, ToolCall):
            expected_binding = (
                (None, None)
                if parent is None
                else (node.descriptor.binding_id, task_step_request_checksum(original))
            )
            if (root.tool_slot, root.native_request_hash) != expected_binding:
                raise InvalidMutation("Result Tool parent slot or native request binding differs")
        if isinstance(attempt, ToolCallAttempt):
            if parent is None and attempt.parent_skill_attempt_id is not None:
                raise InvalidMutation("Top-level Tool result has a Skill attempt parent")
            if parent is not None:
                parent_attempt = await session.scalar(
                    select(SkillAttempt).where(
                        SkillAttempt.tenant_id == c.scope.tenant_id,
                        SkillAttempt.id == attempt.parent_skill_attempt_id,
                    )
                )
                require_nested_skill_attempt(
                    parent_attempt,
                    tenant_id=c.scope.tenant_id,
                    registration_id=parent[0],
                    task_id=c.owner_id,
                    actor_principal_id=c.actor_principal_id,
                    native_attempt=doc.native_attempt,
                    request_checksum=task_step_request_checksum(original),
                )
        candidate = state.request.decision.cognition.decision
        assert candidate is not None
        kind = "skill_run" if model is SkillRunResult else "tool_call"
        checksum = payload_checksum(doc.model_dump(mode="json"))
        if (
            assembly_bytes(root.snapshot) != assembly_bytes(expected_snapshot)
            or assembly_bytes(row.body) != assembly_bytes(doc.model_dump(mode="json"))
        ) or (
            (
                row.id,
                row.registration_id,
                row.attempt_id,
                row.task_id,
                row.output_artifact_id,
                row.output_artifact_version,
                row.output_checksum,
                row.checksum,
                row.created_by,
                row.created_at,
                row.body,
            )
            != (
                uuid5(doc.attempt_id, "result"),
                doc.registration_id,
                doc.attempt_id,
                c.owner_id,
                doc.output.artifact_id,
                doc.output.artifact_version,
                doc.output.checksum,
                checksum,
                doc.collector_principal_id,
                doc.recorded_at,
                doc.model_dump(mode="json"),
            )
            or (
                doc.kind,
                doc.task_id,
                doc.capability,
                doc.request_checksum,
                doc.implementation_digest,
                doc.output_schema_checksum,
                doc.actor_principal_id,
            )
            != (
                kind,
                c.owner_id,
                ref,
                request_hash,
                contract.binding.implementation_digest,
                contract.binding.output_schema_checksum,
                c.actor_principal_id,
            )
            or (
                root.id,
                root.operation_id,
                root.request_hash,
                root.task_id,
                root.release_id,
                root.organization_id,
                root.workspace_id,
                root.capability_id,
                root.capability_version,
                root.created_by,
                root.decision_evidence_id,
            )
            != (
                uuid5(operation_id, "registration"),
                operation_id,
                request_hash,
                c.owner_id,
                c.release.object_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                ref.object_id,
                ref.version,
                c.actor_principal_id,
                candidate.evidence_id,
            )
            or (
                attempt.registration_id,
                attempt.task_id,
                attempt.snapshot,
                attempt.checksum,
                attempt.id,
                attempt.admitted_by,
            )
            != (
                root.id,
                c.owner_id,
                doc.native_attempt.model_dump(mode="json"),
                payload_checksum(doc.native_attempt.model_dump(mode="json")),
                doc.attempt_id,
                c.actor_principal_id,
            )
            or doc.native_attempt.request_checksum != task_step_request_checksum(original)
        ):
            raise InvalidMutation("Stored output identities or native admission facts differ")
        if (
            (
                attempt.run_generation,
                attempt.namespace,
                attempt.workflow_id,
                attempt.native_run_id,
                attempt.native_activity_id,
                attempt.native_attempt,
            )
            != (
                doc.native_attempt.binding.run_generation,
                doc.native_attempt.binding.namespace,
                doc.native_attempt.binding.workflow_id,
                doc.native_attempt.binding.run_id,
                doc.native_attempt.activity_id,
                doc.native_attempt.attempt,
            )
            or attempt.id != uuid5(root.id, attempt.checksum)
            or doc.native_attempt.binding.run_generation != c.run_generation
        ):
            raise InvalidMutation("Output native identity or generation differs")
        op = await session.scalar(
            select(ActivityOperation).where(
                ActivityOperation.tenant_id == c.scope.tenant_id,
                ActivityOperation.operation_id == operation_id,
            )
        )
        if (
            op is None
            or (op.task_id, op.request_hash, op.operation_type, op.target_type, op.target_id)
            != (c.owner_id, request_hash, kind, ref.kind, ref.object_id)
            or not 1 <= attempt.number <= op.attempt_count <= 3
        ):
            raise InvalidMutation("Output operation or original attempt counter differs")
        if receipt is not None and receipt != TaskAgentReceipt(
            execution_id=row.id,
            step_key=original.step.step_key,
            capability=ref,
            output=doc.output,
            evidence_id=row.evidence_id,
            evidence_checksum=checksum,
            tool_operations=doc.tool_operations,
        ):
            raise InvalidMutation("Prior receipt differs from its real persistent result")
        if receipt is not None and doc.tool_operations != original.step.tool_operations:
            raise InvalidMutation("Result declared Tool count differs from the planned handler")
        prior = {}
        for dependency in original.dependencies:
            previous_model = (
                SkillRunResult if dependency.capability.kind == "skill" else ToolCallResult
            )
            _, previous = await self._one(
                session, state, previous_model, dependency.execution_id, receipt=dependency
            )
            prior[dependency.step_key] = previous
        parameters = state.source.decision.materialize(original.step.step_key, prior)
        if parent is not None and isinstance(
            parameters, (DocumentCitationInput, DocumentFactsInput)
        ):
            parameters = parameters.document
        if (
            type(parameters) is not contract.input_type
            or payload_checksum(parameters.model_dump(mode="json")) != doc.parameter_checksum
        ):
            raise InvalidMutation("Output input parameters differ from the original real inputs")
        if model is ToolCallResult and contract.binding.binding_id in {
            FILE_TOOL_BINDING,
            FILE_TOOL_BINDING_V2,
            FILE_TOOL_BINDING_V3,
        }:
            sent = await session.scalar(
                select(FileToolDispatchRecord).where(
                    FileToolDispatchRecord.tenant_id == c.scope.tenant_id,
                    FileToolDispatchRecord.attempt_id == row.attempt_id,
                )
            )
            if sent is None:
                raise InvalidMutation("File result has no actual persistent dispatch")
            dispatch = (
                FileToolDispatchDocumentV3
                if contract.binding.binding_id == FILE_TOOL_BINDING_V3
                else FileToolDispatchDocumentV2
                if contract.binding.binding_id == FILE_TOOL_BINDING_V2
                else FileToolDispatchDocument
            ).model_validate(sent.body)
            if (
                assembly_bytes(sent.body) != assembly_bytes(dispatch.model_dump(mode="json"))
                or (
                    sent.id,
                    sent.registration_id,
                    sent.attempt_id,
                    sent.task_id,
                    sent.created_by,
                    sent.created_at,
                    sent.checksum,
                )
                != (
                    uuid5(row.attempt_id, "dispatch"),
                    root.id,
                    row.attempt_id,
                    c.owner_id,
                    c.actor_principal_id,
                    dispatch.dispatched_at,
                    payload_checksum(sent.body),
                )
                or (
                    dispatch.registration_id,
                    dispatch.attempt_id,
                    dispatch.task_id,
                    dispatch.actor_principal_id,
                    dispatch.capability,
                    dispatch.native_attempt,
                    dispatch.request_checksum,
                    dispatch.release_checksum,
                    dispatch.parameter_checksum,
                    dispatch.parameters,
                    dispatch.implementation_digest,
                    dispatch.output_schema_checksum,
                )
                != (
                    root.id,
                    row.attempt_id,
                    c.owner_id,
                    c.actor_principal_id,
                    ref,
                    doc.native_attempt,
                    request_hash,
                    c.release.checksum,
                    doc.parameter_checksum,
                    parameters,
                    doc.implementation_digest,
                    doc.output_schema_checksum,
                )
                or doc.recorded_at < dispatch.dispatched_at
            ):
                raise InvalidMutation("File result differs from its actual immutable dispatch")
        obj = await self._registry.get_object(state.subject, AssetKind(ref.kind), ref.object_id)
        if obj.status != "active" or obj.scope != asset_reference_from_contract(ref).scope:
            raise InvalidMutation("Output capability is unavailable or outside its pinned scope")
        await self._actions(
            session,
            state,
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
        evidence = await self._artifacts.get_evidence(state.subject, row.evidence_id)
        link = await session.scalar(
            select(ArtifactEvidenceLink).where(
                ArtifactEvidenceLink.tenant_id == c.scope.tenant_id,
                ArtifactEvidenceLink.id == row.link_id,
            )
        )
        if (
            (row.evidence_id, row.link_id) != (uuid5(row.id, "evidence"), uuid5(row.id, "link"))
            or (
                evidence.id,
                evidence.tenant_id,
                evidence.organization_id,
                evidence.workspace_id,
                evidence.source_kind,
                evidence.source,
                evidence.request_id,
                evidence.service_or_model_version,
                evidence.verification_status,
                evidence.checksum,
                evidence.verification_details,
                evidence.actor_id,
                evidence.data_time,
                evidence.schema_version,
            )
            != (
                row.evidence_id,
                c.scope.tenant_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                CAPABILITY_RESULT_KIND,
                CAPABILITY_RESULT_SOURCE,
                str(row.id),
                doc.implementation_digest,
                "verified",
                checksum,
                doc.model_dump(mode="json"),
                doc.collector_principal_id,
                doc.recorded_at,
                1,
            )
            or link is None
            or (link.artifact_id, link.artifact_version, link.evidence_id, link.status)
            != (doc.output.artifact_id, doc.output.artifact_version, row.evidence_id, "active")
        ):
            raise InvalidMutation("Output Evidence or active Artifact link differs")
        version = await self._output_metadata(state, doc)
        await self._actions(
            session,
            state,
            (
                (
                    AuthorizationRequest(
                        Action.EVIDENCE_READ.value, "evidence", row.evidence_id, state.scope
                    ),
                    ResourceAttributes(status="active"),
                ),
                (
                    AuthorizationRequest(
                        Action.ARTIFACT_READ.value, "artifact", doc.output.artifact_id, state.scope
                    ),
                    ResourceAttributes(status="active"),
                ),
                (
                    AuthorizationRequest(
                        Action.ARTIFACT_DOWNLOAD.value,
                        "artifact",
                        doc.output.artifact_id,
                        state.scope,
                    ),
                    ResourceAttributes(status="active"),
                ),
            ),
        )
        downloaded = await self._artifacts.download_bounded(
            state.subject, doc.output.artifact_id, doc.output.artifact_version, max_bytes=131072
        )
        if (downloaded.media_type, downloaded.checksum, downloaded.size_bytes) != (
            "application/json",
            doc.output.checksum,
            len(downloaded.content),
        ) or hashlib.sha256(downloaded.content).hexdigest() != doc.output.checksum:
            raise InvalidMutation("Output bytes differ from their stored reference")
        if downloaded.size_bytes != version.size_bytes:
            raise InvalidMutation("Output download size differs from its version")
        try:
            decode_json(downloaded.content, max_bytes=131072)
            output = contract.output_type.model_validate_json(downloaded.content, strict=True)
            if assembly_bytes(output.model_dump(mode="json")) != downloaded.content:
                raise ValueError("noncanonical output")
        except ValueError:
            raise InvalidMutation("Output bytes violate the actual typed contract") from None
        if contract.binding.binding_id == DOCUMENT_TOOL_BINDING:
            if (
                not isinstance(row, ToolCallResult)
                or not isinstance(parameters, DocumentReadInput)
                or not isinstance(output, DocumentReadOutput)
            ):
                raise InvalidMutation("Document result has a different concrete output contract")
            await self._document_transport(session, state, row, doc, parameters, output)
        elif contract.binding.binding_id == FILE_TOOL_BINDING_V2:
            if (
                type(parameters) is not FileInspectionInput
                or type(output) is not FileInspectionOutputV2
            ):
                raise InvalidMutation("File V2 output has a different exact binding/schema")
            source_bytes = await self._artifacts.download_bounded(
                state.subject,
                parameters.artifact.artifact_id,
                parameters.artifact.artifact_version,
                max_bytes=parameters.expected_size_bytes,
            )
            recheck_file_output_v2(parameters, source_bytes, output)
        elif contract.binding.binding_id == FILE_TOOL_BINDING_V3:
            if (
                type(parameters) is not FileInspectionInputV3
                or type(output) is not FileInspectionOutputV3
            ):
                raise InvalidMutation("File V3 output has a different exact binding/schema")
            source_bytes = await self._artifacts.download_bounded(
                state.subject,
                parameters.artifact.artifact_id,
                parameters.artifact.artifact_version,
                max_bytes=parameters.expected_size_bytes,
            )
            recheck_file_output_v3(parameters, source_bytes, output)
        children = [
            await self._one(session, state, ToolCallResult, child, parent=(root.id, original))
            for child in doc.child_result_ids
        ]
        state.proofs.append((row.link_id, row.evidence_id, doc))
        if contract.binding.binding_id == DELIVERY_REVIEW_SKILL_BINDING:
            if (
                doc.kind != "skill_run"
                or doc.tool_operations != 0
                or children
                or type(parameters) is not DeliveryReviewInput
                or type(output) is not DeliveryReviewOutput
                or set(prior) != {parameters.delivery_step, parameters.source_step}
            ):
                raise InvalidMutation(
                    "Pure review differs from its exact original read dependencies"
                )
            try:
                reviewed = await review_delivery(parameters, prior)
            except ValueError:
                raise InvalidMutation(
                    "Review dependencies violate the actual source contracts"
                ) from None
            if reviewed != output:
                raise InvalidMutation("Review output differs from its actual original Tool results")
            return parameters, output
        if doc.kind == "skill_run":
            if len(children) != 1:
                raise InvalidMutation(
                    "No trusted materialized handler exists for these Skill children"
                )
            tools = _RecordedTool(*children[0])
            rebuilt: FrozenContract
            try:
                if (
                    contract.binding.binding_id == FILE_SKILL_BINDING_V2
                    and type(parameters) is FileInspectionInput
                    and type(output) is FileVerificationOutputV2
                ):
                    rebuilt = await verify_file_v2(parameters, RecordedFileToolV2(*children[0]))
                elif (
                    contract.binding.binding_id == FILE_SKILL_BINDING_V3
                    and type(parameters) is FileInspectionInputV3
                    and type(output) is FileVerificationOutputV3
                ):
                    rebuilt = await verify_file_v3(parameters, RecordedFileToolV3(*children[0]))
                elif isinstance(parameters, FileInspectionInput) and isinstance(
                    output, FileVerificationOutput
                ):
                    rebuilt = await verify_file(parameters, tools)
                elif isinstance(parameters, DocumentCitationInput) and isinstance(
                    output, DocumentCitationOutput
                ):
                    rebuilt = await cite_document(parameters, tools)
                elif isinstance(parameters, DocumentFactsInput) and isinstance(
                    output, DocumentFactsOutput
                ):
                    rebuilt = await extract_document_facts(parameters, tools)
                else:
                    raise InvalidMutation(
                        "Stored Skill has no trusted deterministic result verifier"
                    )
            except ValueError:
                raise InvalidMutation("Stored Skill children violate the verified inputs") from None
            if rebuilt != output:
                raise InvalidMutation("Skill output differs from its actual Tool results")
        return parameters, output
