"""Recompute historical read-only Skill/Tool content under current reader permissions.

No live Task authority, Gateway dispatch, provider request, Evidence write or score.
The inventory and original checked decision are independently collected and fenced.
"""

import asyncio
import base64
import hashlib
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass, field
from importlib.resources import files
from typing import cast
from uuid import UUID

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.agent_decisions import AgentCapabilityContract, materialize_checked_step
from gridcrew_application.artifacts import (
    ArtifactDownload,
    ArtifactRecord,
    ArtifactService,
    ArtifactVersionRecord,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.delivery_review import review_delivery
from gridcrew_application.document_facts import extract_document_facts
from gridcrew_application.evaluation_approval_sources import HistoricalApprovalNativeReader
from gridcrew_application.evaluation_cohorts import V58_CONTENT_VERIFIER, uses_v58_original_sources
from gridcrew_application.evaluation_decision_sources import (
    EvaluationDecisionAnalysisReader,
    HistoricalDecisionAnalysis,
)
from gridcrew_application.file_inspection_v2 import verify_file_v2
from gridcrew_application.file_inspection_v3 import verify_file_v3
from gridcrew_application.platform_skills import cite_document, verify_file
from gridcrew_application.policy import Action
from gridcrew_contracts.assembly import FrozenContract, PayloadReference
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.delivery_review import (
    DELIVERY_REVIEW_SKILL_BINDING,
    DeliveryReviewInput,
    DeliveryReviewOutput,
)
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.document_facts import DocumentFactsInput, DocumentFactsOutput
from gridcrew_contracts.document_tool_dispatches import (
    DOCUMENT_TOOL_BINDING,
    DocumentToolDispatchDocument,
)
from gridcrew_contracts.document_transport import DocumentTransportDocument
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_contents import (
    EvaluationCaseContentSources,
    HistoricalCapabilityContent,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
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
from gridcrew_contracts.task_agent import (
    TaskAgentNestedToolRequest,
    TaskAgentReceipt,
    TaskAgentStep,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_domain.assembly import AssetKind, payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.capability_outputs import _RecordedTool, require_nested_skill_attempt
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.document_tool_dispatch_models import DocumentToolDispatchRecord
from gridcrew_persistence.evaluation_capability_sources import (
    SqlEvaluationCapabilitySources,
    _Rows,
    _rows,
)
from gridcrew_persistence.evaluation_case_materialization import CaseSourceMaterialization
from gridcrew_persistence.evaluation_publication_contents import HistoricalPublicationContents
from gridcrew_persistence.file_content_v2 import RecordedFileToolV2, recheck_file_output_v2
from gridcrew_persistence.file_content_v3 import RecordedFileToolV3, recheck_file_output_v3
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.models import ArtifactEvidenceLink
from gridcrew_persistence.selected_permissions import require_current_actions

FileInspector = Callable[
    [ArtifactService, AuthorizationSubject, FileInspectionInput], Awaitable[FileInspectionOutput]
]


def _results(rows: _Rows) -> tuple[SkillRunResult | ToolCallResult, ...]:
    return cast(
        tuple[SkillRunResult | ToolCallResult, ...], (*rows.skill_results, *rows.tool_results)
    )


def _roots(rows: _Rows) -> tuple[SkillRun | ToolCall, ...]:
    return cast(tuple[SkillRun | ToolCall, ...], (*rows.skills, *rows.tools))


@dataclass
class _Read:
    subject: AuthorizationSubject
    scope: ResourceScope
    inventory: EvaluationCaseCapabilitySources
    analysis: HistoricalDecisionAnalysis
    rows: _Rows
    proofs: dict[UUID, HistoricalCapabilityContent] = field(default_factory=dict)
    values: dict[UUID, tuple[FrozenContract, FrozenContract] | None] = field(default_factory=dict)
    active: set[UUID] = field(default_factory=set)
    artifacts: dict[PayloadReference, tuple[ArtifactRecord, ArtifactVersionRecord]] = field(
        default_factory=dict
    )
    targets: list[tuple[AuthorizationRequest, ResourceAttributes]] = field(default_factory=list)
    links: dict[UUID, str] = field(default_factory=dict)


class SqlEvaluationContentSources:
    def __init__(
        self,
        inventory: SqlEvaluationCapabilitySources,
        decisions: EvaluationDecisionAnalysisReader,
        contracts: Sequence[AgentCapabilityContract],
        file_inspector: FileInspector,
        *,
        publication_environments: ConnectorEnvironmentService | None = None,
        native_approvals: HistoricalApprovalNativeReader | None = None,
        materialization: CaseSourceMaterialization | None = None,
    ) -> None:
        self._materialization = materialization
        self._inventory, self._decisions = inventory, decisions
        from gridcrew_application.historical_descriptors import archived_contracts

        self._contracts = (*tuple(contracts), *archived_contracts(tuple(contracts)))
        self._file_inspector = file_inspector
        self._publication_environments = publication_environments
        self._native_approvals = native_approvals
        self._checksum = payload_checksum(
            {
                "sources": {
                    f"{package}/{name}": hashlib.sha256(
                        files(package).joinpath(name).read_bytes()
                    ).hexdigest()
                    for package, names in (
                        (
                            "gridcrew_application",
                            (
                                "agent_decisions.py",
                                "platform_skills.py",
                                "file_inspection_v2.py",
                                "file_inspection_v3.py",
                                "document_facts.py",
                                "delivery_review.py",
                                "artifacts.py",
                                "evaluation_decision_sources.py",
                                "connector_environments.py",
                                "evaluation_approval_sources.py",
                                "historical_file_tool_authorization_v2.py",
                                "historical_file_tool_authorization_v3.py",
                            ),
                        ),
                        (
                            "gridcrew_persistence",
                            (
                                "evaluation_content_sources.py",
                                "file_content_v2.py",
                                "file_content_v3.py",
                                "historical_file_tool_authorizations.py",
                                "evaluation_publication_contents.py",
                                "evaluation_capability_sources.py",
                                "evaluation_decision_sources.py",
                                "capability_outputs.py",
                                "evaluation_model_sources.py",
                                "publication_facts.py",
                                "task_agent_approval_documents.py",
                                "selected_permissions.py",
                                "connector_environments.py",
                                "approval_facts.py",
                            ),
                        ),
                        (
                            "gridcrew_contracts",
                            (
                                "evaluation_contents.py",
                                "capability_results.py",
                                "document_connector.py",
                                "document_transport.py",
                                "platform_skills.py",
                                "file_inspection_v2.py",
                                "file_inspection_v3.py",
                                "file_tool_dispatches_v2.py",
                                "file_tool_dispatches_v3.py",
                                "document_facts.py",
                                "delivery_review.py",
                                "document_publications.py",
                                "task_publication_previews.py",
                                "task_publication_results.py",
                                "task_publication_dispatches.py",
                                "task_agent_approval.py",
                                "connector_environments.py",
                                "evaluation_approvals.py",
                                "task_agent_approval_round.py",
                                "task_commands.py",
                            ),
                        ),
                    )
                    for name in names
                },
                "contracts": [
                    {
                        "kind": c.binding.kind.value,
                        "binding_id": c.binding.binding_id,
                        "implementation_digest": c.binding.implementation_digest,
                        "input_schema_checksum": c.binding.input_schema_checksum,
                        "output_schema_checksum": c.binding.output_schema_checksum,
                        "effect": c.effect,
                        "tool_operations": c.tool_operations,
                    }
                    for c in self._contracts
                ],
                "native_approval_verifier": native_approvals.verifier_checksum
                if native_approvals is not None
                else None,
            }
        )
        from gridcrew_application.evaluation_prior_fault_inputs import (
            prior_fault_input_verifier_checksum,
        )
        from gridcrew_application.historical_descriptors import (
            historical_descriptor_verifier_checksum,
        )

        self._checksum = payload_checksum(
            {
                "prior_fault_inputs": prior_fault_input_verifier_checksum(),
                "current_reader": self._checksum,
                "historical_descriptors": historical_descriptor_verifier_checksum(),
            }
        )

    async def _metadata(
        self, state: _Read, ref: PayloadReference
    ) -> tuple[ArtifactRecord, ArtifactVersionRecord]:
        artifacts = self._inventory._artifacts
        artifact = await artifacts.get_artifact(state.subject, ref.artifact_id)
        versions = await artifacts.list_versions(state.subject, ref.artifact_id)
        version = next((v for v in versions if v.version == ref.artifact_version), None)
        if (
            (artifact.tenant_id, artifact.organization_id, artifact.workspace_id)
            != (state.scope.tenant_id, state.scope.organization_id, state.scope.workspace_id)
            or artifact.id != ref.artifact_id
            or artifact.status != "active"
            or version is None
            or version.scan_status not in {"not_scanned", "clean"}
            or version.artifact_id != ref.artifact_id
            or (version.checksum, version.storage_status) != (ref.checksum, "available")
        ):
            raise InvalidMutation("Historical content Artifact is unavailable or outside its scope")
        return artifact, version

    async def _download(self, state: _Read, ref: PayloadReference, bound: int) -> ArtifactDownload:
        metadata = await self._metadata(state, ref)
        previous = state.artifacts.setdefault(ref, metadata)
        if previous != metadata:
            raise InvalidMutation("Historical content Artifact metadata changed")
        for action in (Action.ARTIFACT_READ, Action.ARTIFACT_DOWNLOAD):
            state.targets.append(
                (
                    AuthorizationRequest(action.value, "artifact", ref.artifact_id, state.scope),
                    ResourceAttributes(status="active"),
                )
            )
        downloaded = await self._inventory._artifacts.download_bounded(
            state.subject, ref.artifact_id, ref.artifact_version, max_bytes=bound
        )
        if (
            downloaded.checksum != ref.checksum
            or downloaded.media_type != metadata[1].media_type
            or downloaded.size_bytes != metadata[1].size_bytes
            or downloaded.size_bytes != len(downloaded.content)
            or hashlib.sha256(downloaded.content).hexdigest() != ref.checksum
        ):
            raise InvalidMutation("Historical content bytes differ from the original Artifact")
        return downloaded

    async def _link(
        self, session: AsyncSession, state: _Read, proof: DocumentTransportDocument
    ) -> None:
        links = tuple(
            await session.scalars(
                select(ArtifactEvidenceLink)
                .where(
                    ArtifactEvidenceLink.tenant_id == state.subject.tenant_id,
                    ArtifactEvidenceLink.id == proof.raw_link_id,
                )
                .execution_options(populate_existing=True)
            )
        )
        if len(links) != 1 or (
            links[0].artifact_id,
            links[0].artifact_version,
            links[0].evidence_id,
            links[0].relation_type,
            links[0].status,
            links[0].created_by,
        ) != (
            proof.raw.artifact_id,
            proof.raw.artifact_version,
            proof.evidence_id,
            "supports",
            "active",
            proof.collector_principal_id,
        ):
            raise InvalidMutation("Historical raw response has no original active Evidence link")
        row = links[0]
        stamp = payload_checksum(
            {k: str(getattr(row, k)) for k in row.__mapper__.column_attrs.keys()}
        )
        if state.links.setdefault(row.id, stamp) != stamp:
            raise InvalidMutation("Historical raw response link changed during content reads")

    @staticmethod
    def _receipt(state: _Read, receipt: TaskAgentReceipt) -> SkillRunResult | ToolCallResult:
        rows = [r for r in _results(state.rows) if r.id == receipt.execution_id]
        if len(rows) != 1:
            raise InvalidMutation("Historical dependency has no exact stored result")
        row = rows[0]
        doc = CapabilityResultDocument.model_validate(row.body)
        root = next(
            r for r in state.inventory.registrations if r.registration_id == row.registration_id
        )
        if receipt != TaskAgentReceipt(
            execution_id=row.id,
            step_key=root.step_key,
            capability=root.capability,
            output=doc.output,
            evidence_id=row.evidence_id,
            evidence_checksum=row.checksum,
            tool_operations=doc.tool_operations,
        ):
            raise InvalidMutation("Historical dependency receipt differs from its real result")
        return row

    async def _one(
        self, session: AsyncSession, state: _Read, row: SkillRunResult | ToolCallResult
    ) -> tuple[FrozenContract, FrozenContract] | None:
        if row.id in state.active:
            raise InvalidMutation("Historical capability result graph contains a cycle")
        if row.id in state.values:
            return state.values[row.id]
        state.active.add(row.id)
        try:
            value = await self._value(session, state, row)
            state.values[row.id] = value
            if value is None:
                state.proofs[row.id] = HistoricalCapabilityContent(
                    result_id=row.id, verification="not_recheckable"
                )
            return value
        finally:
            state.active.remove(row.id)

    async def _value(
        self, session: AsyncSession, state: _Read, row: SkillRunResult | ToolCallResult
    ) -> tuple[FrozenContract, FrozenContract] | None:
        registration = next(
            r for r in state.inventory.registrations if r.registration_id == row.registration_id
        )
        checked = state.analysis.checks.get(registration.decision_evidence_id)
        if checked is None:
            return None
        root = next(r for r in _roots(state.rows) if r.id == row.registration_id)
        operation = next(o for o in state.rows.operations if o.operation_id == root.operation_id)
        frame = SqlEvaluationCapabilitySources._request(root, operation)[0]
        if not isinstance(frame, (TaskAgentStepRequest, TaskAgentNestedToolRequest)):
            raise InvalidMutation("Historical legacy result has a publication request")
        parent = frame.parent if isinstance(frame, TaskAgentNestedToolRequest) else frame
        step = next((s for s in checked.steps if s.proposal.step_key == parent.step.step_key), None)
        if (
            step is None
            or parent.step
            != TaskAgentStep(
                step_key=step.proposal.step_key,
                capability=step.proposal.capability,
                depends_on=step.proposal.depends_on,
                tool_operations=step.contract.tool_operations,
            )
            or {d.step_key for d in parent.dependencies} != set(step.proposal.depends_on)
            or len(parent.dependencies) != len(step.proposal.depends_on)
        ):
            raise InvalidMutation("Historical result step differs from its rechecked original plan")
        contracts = [
            c
            for c in self._contracts
            if (
                c.binding.kind.value,
                c.binding.implementation_digest,
                c.binding.input_schema_checksum,
                c.binding.output_schema_checksum,
            )
            == (
                registration.capability.kind,
                registration.implementation_digest,
                registration.input_schema_checksum,
                registration.output_schema_checksum,
            )
        ]
        if len(contracts) != 1 or contracts[0].effect != "read":
            return None
        contract = contracts[0]
        if isinstance(frame, TaskAgentNestedToolRequest):
            version = await self._inventory._registry.get_version(
                state.subject,
                AssetKind.SKILL,
                parent.step.capability.object_id,
                parent.step.capability.version,
            )
            if not any(
                d.reference.to_payload() == frame.tool.model_dump(mode="json")
                for d in version.definition.dependencies
            ):
                raise InvalidMutation(
                    "Historical nested Tool is outside its original Skill dependencies"
                )
        elif contract != step.contract:
            raise InvalidMutation("Historical result does not use its actual checked handler")
        prior: dict[str, FrozenContract] = {}
        for receipt in parent.dependencies:
            previous = self._receipt(state, receipt)
            previous_root = next(
                r
                for r in state.inventory.registrations
                if r.registration_id == previous.registration_id
            )
            if (
                previous_root.decision_evidence_id != registration.decision_evidence_id
                or previous_root.parent_skill_run_id is not None
                or previous.created_at > root.created_at
            ):
                raise InvalidMutation(
                    "Historical dependency belongs to another decision or later step"
                )
            rebuilt = await self._one(session, state, previous)
            if rebuilt is None:
                return None
            prior[receipt.step_key] = rebuilt[1]
        parameters = materialize_checked_step(checked.steps, parent.step.step_key, prior)
        if isinstance(frame, TaskAgentNestedToolRequest) and isinstance(
            parameters, (DocumentCitationInput, DocumentFactsInput)
        ):
            parameters = parameters.document
        doc = CapabilityResultDocument.model_validate(row.body)
        if (
            type(parameters) is not contract.input_type
            or payload_checksum(parameters.model_dump(mode="json")) != doc.parameter_checksum
        ):
            raise InvalidMutation(
                "Historical result parameters differ from the original checked inputs"
            )
        raw = await self._download(state, doc.output, 131072)
        decode_json(raw.content, max_bytes=131072)
        output = contract.output_type.model_validate_json(raw.content, strict=True)
        if (
            raw.media_type != "application/json"
            or assembly_bytes(output.model_dump(mode="json")) != raw.content
        ):
            raise InvalidMutation("Historical result violates its canonical typed output contract")
        response_checksum = None
        if isinstance(row, ToolCallResult):
            dispatches = [
                d
                for d in cast(
                    tuple[FileToolDispatchRecord | DocumentToolDispatchRecord, ...],
                    (*state.rows.files, *state.rows.documents),
                )
                if d.attempt_id == row.attempt_id
            ]
            if len(dispatches) != 1:
                raise InvalidMutation("Historical verified Tool result needs its actual dispatch")
            sent_row = dispatches[0]
            sent = (
                FileToolDispatchDocumentV3
                if contract.binding.binding_id == FILE_TOOL_BINDING_V3
                else FileToolDispatchDocumentV2
                if contract.binding.binding_id == FILE_TOOL_BINDING_V2
                else FileToolDispatchDocument
                if contract.binding.binding_id == FILE_TOOL_BINDING
                else DocumentToolDispatchDocument
            ).model_validate(sent_row.body)
            if (
                sent.parameters != parameters
                or sent.parameter_checksum != doc.parameter_checksum
                or sent.release_checksum != parent.decision.inputs.context.release.checksum
                or sent.actor_principal_id != doc.actor_principal_id
                or doc.recorded_at < sent.dispatched_at
            ):
                raise InvalidMutation("Historical Tool dispatch differs from its actual parameters")
            if contract.binding.binding_id == FILE_TOOL_BINDING_V2:
                if (
                    type(parameters) is not FileInspectionInput
                    or type(output) is not FileInspectionOutputV2
                ):
                    raise InvalidMutation("Historical V2 File binding/schema differs")
                source_bytes = await self._download(
                    state, parameters.artifact, parameters.expected_size_bytes
                )
                recheck_file_output_v2(parameters, source_bytes, output)
            elif contract.binding.binding_id == FILE_TOOL_BINDING_V3:
                if (
                    type(parameters) is not FileInspectionInputV3
                    or type(output) is not FileInspectionOutputV3
                ):
                    raise InvalidMutation("Historical V3 File binding/schema differs")
                source_bytes = await self._download(
                    state, parameters.artifact, parameters.expected_size_bytes
                )
                recheck_file_output_v3(parameters, source_bytes, output)
            elif (
                isinstance(parameters, FileInspectionInput)
                and isinstance(output, FileInspectionOutput)
                and contract.binding.binding_id == FILE_TOOL_BINDING
            ):
                await self._download(state, parameters.artifact, parameters.expected_size_bytes)
                actual = await self._file_inspector(
                    self._inventory._artifacts, state.subject, parameters
                )
                if actual != output:
                    raise InvalidMutation(
                        "Historical File result differs from its actual input bytes"
                    )
            elif (
                isinstance(parameters, DocumentReadInput)
                and isinstance(output, DocumentReadOutput)
                and isinstance(sent, DocumentToolDispatchDocument)
                and contract.binding.binding_id == DOCUMENT_TOOL_BINDING
            ):
                transports = [t for t in state.rows.transports if t.result_id == row.id]
                if len(transports) != 1:
                    raise InvalidMutation("Historical Document result has no captured HTTP bytes")
                proof = DocumentTransportDocument.model_validate(transports[0].body)
                await self._link(session, state, proof)
                original = await self._download(state, proof.raw, 98304)
                if state.artifacts[proof.raw][1].created_by != proof.collector_principal_id:
                    raise InvalidMutation("Historical raw response has another byte collector")
                decode_json(original.content, max_bytes=98304)
                wire = DocumentReadOutput.model_validate_json(original.content, strict=True)
                content = base64.b64decode(wire.content_base64, validate=True)
                if hashlib.sha256(content).hexdigest() != parameters.expected_checksum:
                    raise InvalidMutation("Historical Document content SHA differs from its input")
                content.decode("utf-8", errors="strict")
                if wire.media_type == "application/json":
                    decode_json(content, max_bytes=65536)
                if (
                    original.media_type != "application/json"
                    or original.size_bytes != proof.raw_size_bytes
                    or wire != output
                    or (
                        wire.request_key,
                        wire.document_key,
                        wire.document_version,
                        wire.checksum,
                        wire.size_bytes,
                        wire.receipt_id,
                    )
                    != (
                        sent.operation_key,
                        parameters.document_key,
                        parameters.document_version,
                        parameters.expected_checksum,
                        len(content),
                        proof.server_receipt_id,
                    )
                    or hashlib.sha256(content).hexdigest() != parameters.expected_checksum
                ):
                    raise InvalidMutation(
                        "Historical Document content or original HTTP receipt differs"
                    )
                response_checksum = proof.raw.checksum
            else:
                return None
        elif contract.binding.binding_id == DELIVERY_REVIEW_SKILL_BINDING:
            if (
                doc.kind != "skill_run"
                or doc.tool_operations != 0
                or doc.child_result_ids
                or type(parameters) is not DeliveryReviewInput
                or type(output) is not DeliveryReviewOutput
                or set(prior) != {parameters.delivery_step, parameters.source_step}
            ):
                raise InvalidMutation("Historical review has different original read dependencies")
            if await review_delivery(parameters, prior) != output:
                raise InvalidMutation("Historical review differs from actual original Tool bytes")
        else:
            children = [
                r for key in doc.child_result_ids for r in state.rows.tool_results if r.id == key
            ]
            if len(children) != 1:
                raise InvalidMutation("Historical Skill requires its one concrete Tool result")
            child = children[0]
            admitted = next((a for a in state.rows.tool_attempts if a.id == child.attempt_id), None)
            child_root = next((r for r in state.rows.tools if r.id == child.registration_id), None)
            child_doc = CapabilityResultDocument.model_validate(child.body)
            request_checksum = task_step_request_checksum(parent)
            if (
                admitted is None
                or child_root is None
                or child_root.parent_skill_run_id != row.registration_id
                or TaskAgentNestedToolRequest.model_validate(child_root.snapshot).parent != parent
                or child_root.native_request_hash != request_checksum
                or admitted.snapshot != child_doc.native_attempt.model_dump(mode="json")
                or admitted.checksum != payload_checksum(admitted.snapshot)
            ):
                raise InvalidMutation("Historical Skill child has no exact original parent binding")
            original_parent = next(
                (a for a in state.rows.skill_attempts if a.id == admitted.parent_skill_attempt_id),
                None,
            )
            c = parent.decision.inputs.context
            require_nested_skill_attempt(
                original_parent,
                tenant_id=c.scope.tenant_id,
                registration_id=row.registration_id,
                task_id=row.task_id,
                actor_principal_id=c.actor_principal_id,
                native_attempt=child_doc.native_attempt,
                request_checksum=request_checksum,
            )
            value = await self._one(session, state, child)
            if value is None:
                return None
            tools = _RecordedTool(*value)
            rebuilt_skill: FrozenContract
            if contract.binding.binding_id == FILE_SKILL_BINDING_V2:
                if (
                    type(parameters) is not FileInspectionInput
                    or type(output) is not FileVerificationOutputV2
                ):
                    raise InvalidMutation("Historical V2 File Skill binding/schema differs")
                rebuilt_skill = await verify_file_v2(parameters, RecordedFileToolV2(*value))
            elif contract.binding.binding_id == FILE_SKILL_BINDING_V3:
                if (
                    type(parameters) is not FileInspectionInputV3
                    or type(output) is not FileVerificationOutputV3
                ):
                    raise InvalidMutation("Historical V3 File Skill binding/schema differs")
                rebuilt_skill = await verify_file_v3(parameters, RecordedFileToolV3(*value))
            elif isinstance(parameters, FileInspectionInput) and isinstance(
                output, FileVerificationOutput
            ):
                rebuilt_skill = await verify_file(parameters, tools)
            elif isinstance(parameters, DocumentCitationInput) and isinstance(
                output, DocumentCitationOutput
            ):
                rebuilt_skill = await cite_document(parameters, tools)
            elif isinstance(parameters, DocumentFactsInput) and isinstance(
                output, DocumentFactsOutput
            ):
                rebuilt_skill = await extract_document_facts(parameters, tools)
            else:
                return None
            if rebuilt_skill != output:
                raise InvalidMutation(
                    "Historical Skill content or quotation differs from actual Tool bytes"
                )
        state.proofs[row.id] = HistoricalCapabilityContent(
            result_id=row.id,
            verification="verified",
            output_bytes=raw.size_bytes,
            parameter_checksum=doc.parameter_checksum,
            raw_response_checksum=response_checksum,
        )
        return parameters, output

    async def read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCaseContentSources:
        try:
            async with asyncio.timeout(120):
                if self._materialization is not None:
                    return await self._materialization.root(
                        self, "contents", subject, source, lambda: self._read(subject, source)
                    )
                return await self._read(subject, source)
        except TimeoutError:
            raise InvalidMutation("Historical content reads exceeded their bound") from None
        except ValueError:
            raise InvalidMutation("Historical content has invalid stored data") from None

    async def _read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCaseContentSources:
        source = EvaluationCaseNativeSources.model_validate(source.model_dump())
        if source.runs[-1].status in {"running", "continued_as_new"}:
            raise InvalidMutation("Historical content requires a closed native Task chain")
        inventory = await self._inventory.read(subject, source)
        task = await self._inventory._tasks.get_task(subject, source.task_id)
        task_stamp = hashlib.sha256(
            json.dumps(asdict(task), sort_keys=True, default=str).encode()
        ).hexdigest()
        analysis = await self._decisions.read_with_checks(subject, source)
        if analysis.source != inventory.decisions:
            raise InvalidMutation(
                "Historical checked parameters differ from the collected decisions"
            )
        target = source.runs[0].target
        scope = ResourceScope(subject.tenant_id, target.organization_id, target.workspace_id)
        async with self._inventory._sessions() as session:
            rows = await _rows(session, subject.tenant_id, source.task_id)
            if rows.stamp() != inventory.sql_source_checksum:
                raise InvalidMutation("Historical result rows changed before content reads")
            state = _Read(subject, scope, inventory, analysis, rows)
            for row in _results(rows):
                await self._one(session, state, row)
            publication_reader = (
                HistoricalPublicationContents(self, state, source, self._publication_environments)
                if self._publication_environments is not None
                else None
            )
            publication_proofs = (
                await publication_reader.collect(session) if publication_reader else ()
            )
            if (
                await _rows(session, subject.tenant_id, source.task_id)
            ).stamp() != inventory.sql_source_checksum:
                raise InvalidMutation("Historical result rows changed during content reads")
        current_analysis = await self._decisions.read_with_checks(subject, source)
        if current_analysis != analysis or await self._inventory.read(subject, source) != inventory:
            raise InvalidMutation("Historical sources changed after content I/O")
        async with self._inventory._sessions() as session:
            if (
                await _rows(session, subject.tenant_id, source.task_id)
            ).stamp() != inventory.sql_source_checksum:
                raise InvalidMutation("Historical result rows changed after source rechecks")
            for transport in rows.transports:
                proof = DocumentTransportDocument.model_validate(transport.body)
                if proof.raw_link_id in state.links:
                    await self._link(session, state, proof)
        for ref, metadata in tuple(state.artifacts.items()):
            if await self._metadata(state, ref) != metadata:
                raise InvalidMutation("Historical Artifact metadata changed after content I/O")
        # Include the Task's real owner and all capability/read metadata in the final
        # current IAM snapshot, after additional Artifact downloads and metadata I/O.
        async with self._inventory._sessions() as session:
            from gridcrew_persistence.evaluation_model_sources import _EvidenceReads

            reads = _EvidenceReads(self._inventory._artifacts, subject)
            for root in _roots(rows):
                await self._inventory._registration(
                    subject, source, inventory.decisions, rows, root, state.targets
                )
            for row in _results(rows):
                registration = next(
                    r for r in inventory.registrations if r.registration_id == row.registration_id
                )
                await self._inventory._result(
                    session, subject, reads, row, registration, scope, state.targets
                )
            await reads.recheck()
            if publication_reader is not None:
                await publication_reader.recheck(session)
            if (
                await _rows(session, subject.tenant_id, source.task_id)
            ).stamp() != inventory.sql_source_checksum:
                raise InvalidMutation("Historical result rows changed during final metadata reads")
        current_task = await self._inventory._tasks.get_task(subject, source.task_id)
        if (
            hashlib.sha256(
                json.dumps(asdict(current_task), sort_keys=True, default=str).encode()
            ).hexdigest()
            != task_stamp
        ):
            raise InvalidMutation("Historical Task changed after content I/O")
        attrs = ResourceAttributes(
            task.owner_principal_id, task.execution.state if task.execution else "pending"
        )
        for action, kind in (
            (Action.TASK_READ, "task"),
            (Action.EXECUTION_READ, "workflow_execution"),
        ):
            state.targets.append((AuthorizationRequest(action.value, kind, task.id, scope), attrs))
        for call in inventory.decisions.models.calls:
            pin = call.inputs.context.release
            state.targets.append(
                (
                    AuthorizationRequest(
                        Action.EMPLOYEE_RELEASE_READ.value,
                        "employee_release",
                        pin.object_id,
                        ResourceScope(
                            pin.scope.tenant_id, pin.scope.organization_id, pin.scope.workspace_id
                        ),
                    ),
                    ResourceAttributes(),
                )
            )
        await require_current_actions(self._inventory._authorization, subject, tuple(state.targets))
        return EvaluationCaseContentSources(
            capabilities=inventory,
            verifier_checksum=V58_CONTENT_VERIFIER
            if uses_v58_original_sources(source.run_id, source.run_checksum)
            else self._checksum,
            contents=tuple(state.proofs[r.id] for r in _results(rows)),
            publications=publication_proofs,
            pending_publication_registration_ids=tuple(
                r.registration_id
                for r in inventory.registrations
                if r.kind in {"publication", "publication_preview"}
                and not any(
                    p.registration_id == r.registration_id
                    and p.verification == "captured_graph_verified"
                    for p in publication_proofs
                )
            ),
        )
