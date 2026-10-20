"""Explicit persisted-result/SQL/storage history doubles, not a runtime producer or acceptance.

Tool/Skill output bytes are derived from synthetic data; identities below are test database data.
"""

import base64
import hashlib
from datetime import UTC, datetime
from typing import Literal, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4, uuid5

import pytest
from gridcrew_application import ArtifactRecord, ArtifactService
from gridcrew_application.artifacts import ArtifactDownload, ArtifactVersionRecord, EvidenceRecord
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.document_facts import extract_document_facts
from gridcrew_application.platform_skills import cite_document, verify_file
from gridcrew_contracts.assembly import FrozenContract, PayloadReference
from gridcrew_contracts.capability_results import (
    CAPABILITY_RESULT_KIND,
    CAPABILITY_RESULT_SOURCE,
    CapabilityResultDocument,
)
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.document_facts import DocumentFactsInput
from gridcrew_contracts.document_tool_dispatches import DocumentToolDispatchDocument
from gridcrew_contracts.document_transport import DocumentTransportDocument
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.file_tool_dispatches import FileToolDispatchDocument
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.platform_skills import (
    DocumentCitationInput,
    FileInspectionInput,
    FileInspectionOutput,
)
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentNestedToolRequest,
    TaskAgentReceipt,
    TaskAgentStep,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_call_checks import SqlCapabilityCallChecks
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.document_tool_dispatch_models import DocumentToolDispatchRecord
from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.models import ActivityOperation, ArtifactEvidenceLink
from gridcrew_tool_gateway.platform_tools import FileInspectionGateway, PlatformToolPermit
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_capability_calls import ACTIONS, CallFixture, call_fixture


class OutputFixture:
    parameters: FileInspectionInput | DocumentCitationInput | DocumentFactsInput
    tool_value: FrozenContract
    expected: FrozenContract
    child: SkillRunResult | ToolCallResult
    result: SkillRunResult | ToolCallResult

    def __init__(self, f: CallFixture) -> None:
        self.f = f
        self.outputs: dict[
            UUID, tuple[ArtifactRecord, ArtifactVersionRecord, ArtifactDownload]
        ] = {}
        self.evidence: dict[UUID, EvidenceRecord] = {}
        d = f.f.f.d
        self.original_artifact, self.original_versions, self.original_download = (
            d.get_artifact,
            d.list_versions,
            d.download,
        )
        d.artifacts.get_artifact.side_effect = self.get_artifact
        d.artifacts.list_versions.side_effect = self.list_versions
        d.artifacts.download.side_effect = self.download
        d.artifacts.download_bounded = AsyncMock(side_effect=self.download_bounded)
        d.artifacts.get_evidence = AsyncMock(side_effect=self.get_evidence)
        sessions = cast(async_sessionmaker[AsyncSession], f.f)
        self.reader = SqlTaskCapabilityOutputs(
            sessions,
            f.f.writer,
            f.checks._registry,
            f.checks._policies,
            cast(ArtifactService, d.artifacts),
            d.contracts,
            environments=cast(ConnectorEnvironmentService, f.environments),
        )
        f.checks = SqlCapabilityCallChecks(
            sessions,
            f.f.writer,
            f.checks._registry,
            f.checks._policies,
            f.checks._platform,
            cast(ArtifactService, d.artifacts),
            f.checks._environments,
            f.nested,
            self.reader,
        )

    async def get_artifact(self, subject: object, identity: UUID) -> object:
        return (
            self.outputs[identity][0]
            if identity in self.outputs
            else await self.original_artifact(subject, identity)
        )

    async def list_versions(self, subject: object, identity: UUID) -> tuple[object, ...]:
        return (
            (self.outputs[identity][1],)
            if identity in self.outputs
            else await self.original_versions(subject, identity)
        )

    async def download(self, subject: object, identity: UUID, version: int) -> ArtifactDownload:
        return (
            self.outputs[identity][2]
            if identity in self.outputs
            else cast(ArtifactDownload, await self.original_download(subject, identity, version))
        )

    async def get_evidence(self, _: object, identity: UUID) -> EvidenceRecord:
        return self.evidence[identity]

    async def download_bounded(
        self, subject: object, identity: UUID, version: int, *, max_bytes: int
    ) -> ArtifactDownload:
        value = await self.download(subject, identity, version)
        assert len(value.content) <= max_bytes
        return value

    async def require_diagnostic_tool(
        self, subject: object, tool: object, digest: str
    ) -> PlatformToolPermit:
        # Software diagnostic execution derives base bytes; this is not a formal producer.
        d = self.f.f.f.d
        return PlatformToolPermit(
            self.f.f.f.original_actor, d.records[d.tool.object_id].descriptor(), digest
        )

    async def inspect_file(self, request: FileInspectionInput) -> FileInspectionOutput:
        assert request == self.parameters
        assert isinstance(self.tool_value, FileInspectionOutput)
        return self.tool_value

    async def read_document(self, request: DocumentReadInput) -> DocumentReadOutput:
        assert (
            isinstance(self.parameters, (DocumentCitationInput, DocumentFactsInput))
            and request == self.parameters.document
        )
        assert isinstance(self.tool_value, DocumentReadOutput)
        return self.tool_value

    def store_result(
        self,
        request: TaskAgentStepRequest | TaskAgentNestedToolRequest,
        parameters: FrozenContract,
        output: FrozenContract,
        native: TaskAgentNativeAttempt,
        *,
        children: tuple[UUID, ...] = (),
    ) -> tuple[SkillRunResult | ToolCallResult, object]:
        f = self.f.f
        parent = request.parent if isinstance(request, TaskAgentNestedToolRequest) else request
        ref = (
            request.tool
            if isinstance(request, TaskAgentNestedToolRequest)
            else request.step.capability
        )
        c = parent.decision.inputs.context
        nested = isinstance(request, TaskAgentNestedToolRequest)
        opid = (
            nested_tool_operation_id(request)
            if isinstance(request, TaskAgentNestedToolRequest)
            else capability_operation_id(parent)
        )
        digest = (
            nested_tool_request_hash(request)
            if isinstance(request, TaskAgentNestedToolRequest)
            else capability_request_hash(parent)
        )
        root_id = uuid5(opid, "registration")
        kind: Literal["skill_run", "tool_call"] = (
            "skill_run" if ref.kind == "skill" else "tool_call"
        )
        root_model = SkillRun if ref.kind == "skill" else ToolCall
        attempt_model = SkillAttempt if ref.kind == "skill" else ToolCallAttempt
        result_model = SkillRunResult if ref.kind == "skill" else ToolCallResult
        descriptor = self.f.f.f.d.records[ref.object_id].descriptor()
        assert (
            descriptor.implementation_digest is not None
            and descriptor.output_schema_checksum is not None
        )
        assert c.scope.organization_id is not None and c.scope.workspace_id is not None
        now = datetime.now(UTC)
        candidate = parent.decision.cognition.decision
        assert candidate is not None
        extra = (
            {}
            if not nested
            else {
                "parent_skill_run_id": uuid5(capability_operation_id(parent), "registration"),
                "tool_slot": descriptor.binding_id,
                "native_request_hash": native.request_checksum,
            }
        )
        root = root_model(
            id=root_id,
            tenant_id=c.scope.tenant_id,
            task_id=c.owner_id,
            release_id=c.release.object_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            operation_id=opid,
            decision_evidence_id=candidate.evidence_id,
            capability_id=ref.object_id,
            capability_version=ref.version,
            request_hash=digest,
            snapshot=request.model_dump(mode="json"),
            created_by=c.actor_principal_id,
            created_at=now,
            **extra,
        )
        f.add(root)
        f.add(
            ActivityOperation(
                tenant_id=c.scope.tenant_id,
                operation_id=opid,
                task_id=c.owner_id,
                operation_type=kind,
                target_type=ref.kind,
                target_id=ref.object_id,
                request_hash=digest,
                state="claimed",
                first_run_id=native.binding.run_id,
                attempt_count=1,
            )
        )
        native_hash = payload_checksum(native.model_dump(mode="json"))
        attempt_id = uuid5(root_id, native_hash)
        parent_attempt = uuid5(uuid5(capability_operation_id(parent), "registration"), native_hash)
        f.add(
            attempt_model(
                id=attempt_id,
                tenant_id=c.scope.tenant_id,
                registration_id=root_id,
                task_id=c.owner_id,
                number=1,
                run_generation=native.binding.run_generation,
                namespace=native.binding.namespace,
                workflow_id=native.binding.workflow_id,
                native_run_id=native.binding.run_id,
                native_activity_id=native.activity_id,
                native_attempt=native.attempt,
                snapshot=native.model_dump(mode="json"),
                checksum=native_hash,
                admitted_by=c.actor_principal_id,
                admitted_at=now,
                **(
                    {"parent_skill_attempt_id": parent_attempt if nested else None}
                    if ref.kind == "tool"
                    else {}
                ),
            )
        )
        identity = uuid5(attempt_id, "result")
        if kind == "tool_call" and isinstance(output, DocumentReadOutput):
            output = output.model_copy(update={"request_key": f"task-document:{opid}"})
            self.tool_value = output
        content = assembly_bytes(output.model_dump(mode="json"))
        sha = hashlib.sha256(content).hexdigest()
        output_id = uuid4()
        pin = PayloadReference(artifact_id=output_id, artifact_version=1, checksum=sha)
        self.outputs[output_id] = (
            ArtifactRecord(
                output_id,
                c.scope.tenant_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                "software-output",
                "Software output",
                "active",
                1,
                1,
            ),
            ArtifactVersionRecord(
                output_id,
                1,
                "software/output",
                sha,
                len(content),
                "application/json",
                "available",
                "clean",
                c.actor_principal_id,
            ),
            ArtifactDownload("output.json", "application/json", sha, len(content), content),
        )
        doc = CapabilityResultDocument(
            kind=kind,
            registration_id=root_id,
            attempt_id=attempt_id,
            task_id=c.owner_id,
            capability=ref,
            request_checksum=digest,
            parameter_checksum=payload_checksum(parameters.model_dump(mode="json")),
            implementation_digest=descriptor.implementation_digest,
            output_schema_checksum=descriptor.output_schema_checksum,
            output=pin,
            native_attempt=native,
            actor_principal_id=c.actor_principal_id,
            collector_principal_id=c.actor_principal_id,
            recorded_at=now,
            tool_operations=1,
            child_result_ids=children,
        )
        if kind == "tool_call" and isinstance(parameters, FileInspectionInput):
            # Explicit history fixture only, never an actual dispatch or owner permit.
            dispatch = FileToolDispatchDocument(
                registration_id=root_id,
                attempt_id=attempt_id,
                task_id=c.owner_id,
                capability=ref,
                request_checksum=digest,
                release_checksum=c.release.checksum,
                parameter_checksum=doc.parameter_checksum,
                implementation_digest=descriptor.implementation_digest,
                output_schema_checksum=descriptor.output_schema_checksum,
                parameters=parameters,
                native_attempt=native,
                actor_principal_id=c.actor_principal_id,
                timeout_seconds=30,
                dispatched_at=now,
            )
            f.add(
                FileToolDispatchRecord(
                    id=uuid5(attempt_id, "dispatch"),
                    tenant_id=c.scope.tenant_id,
                    registration_id=root_id,
                    attempt_id=attempt_id,
                    task_id=c.owner_id,
                    body=dispatch.model_dump(mode="json"),
                    checksum=payload_checksum(dispatch.model_dump(mode="json")),
                    owner_token_digest="f" * 64,
                    created_by=c.actor_principal_id,
                    created_at=now,
                )
            )
        checksum = payload_checksum(doc.model_dump(mode="json"))
        evidence_id, link_id = uuid5(identity, "evidence"), uuid5(identity, "link")
        if (
            kind == "tool_call"
            and isinstance(parameters, DocumentReadInput)
            and isinstance(output, DocumentReadOutput)
        ):
            # Explicit immutable history/HTTP metadata fixtures, not a real send or receipt.
            env = self.f.environments.get_version.return_value
            sent = DocumentToolDispatchDocument(
                registration_id=root_id,
                operation_id=opid,
                attempt_id=attempt_id,
                task_id=c.owner_id,
                capability=ref,
                request_checksum=digest,
                release_checksum=c.release.checksum,
                parameter_checksum=doc.parameter_checksum,
                implementation_digest=descriptor.implementation_digest,
                output_schema_checksum=descriptor.output_schema_checksum,
                parameters=parameters,
                connector=env.snapshot.definition.connector,
                environment=env.reference,
                target=env.snapshot.definition.target,
                target_checksum=env.snapshot.definition.target_checksum,
                operation_key=f"task-document:{opid}",
                native_attempt=native,
                actor_principal_id=c.actor_principal_id,
                timeout_seconds=30,
                dispatched_at=now,
            )
            f.add(
                DocumentToolDispatchRecord(
                    id=uuid5(attempt_id, "dispatch"),
                    tenant_id=c.scope.tenant_id,
                    registration_id=root_id,
                    attempt_id=attempt_id,
                    task_id=c.owner_id,
                    body=sent.model_dump(mode="json"),
                    checksum=payload_checksum(sent.model_dump(mode="json")),
                    owner_token_digest="f" * 64,
                    created_by=c.actor_principal_id,
                    created_at=now,
                )
            )
            raw_id = uuid4()
            raw_link = uuid5(uuid5(attempt_id, "document-transport"), "raw-link")
            raw_pin = PayloadReference(artifact_id=raw_id, artifact_version=1, checksum=sha)
            self.outputs[raw_id] = (
                ArtifactRecord(
                    raw_id,
                    c.scope.tenant_id,
                    c.scope.organization_id,
                    c.scope.workspace_id,
                    "software-http",
                    "Software HTTP",
                    "active",
                    1,
                    1,
                ),
                ArtifactVersionRecord(
                    raw_id,
                    1,
                    "software/http",
                    sha,
                    len(content),
                    "application/json",
                    "available",
                    "clean",
                    c.actor_principal_id,
                ),
                ArtifactDownload("http.json", "application/json", sha, len(content), content),
            )
            proof = DocumentTransportDocument(
                result_id=identity,
                dispatch_id=uuid5(attempt_id, "dispatch"),
                registration_id=root_id,
                attempt_id=attempt_id,
                task_id=c.owner_id,
                evidence_id=evidence_id,
                raw_link_id=raw_link,
                dispatch_checksum=payload_checksum(sent.model_dump(mode="json")),
                raw=raw_pin,
                raw_size_bytes=len(content),
                output_checksum=sha,
                server_receipt_id=output.receipt_id,
                operation_key=sent.operation_key,
                collector_principal_id=c.actor_principal_id,
                observed_at=now,
            )
            f.add(
                ArtifactEvidenceLink(
                    id=raw_link,
                    tenant_id=c.scope.tenant_id,
                    artifact_id=raw_id,
                    artifact_version=1,
                    evidence_id=evidence_id,
                    relation_type="supports",
                    status="active",
                    created_by=c.actor_principal_id,
                    created_at=now,
                )
            )
            f.add(
                DocumentTransportRecord(
                    id=uuid5(attempt_id, "document-transport"),
                    tenant_id=c.scope.tenant_id,
                    result_id=identity,
                    dispatch_id=proof.dispatch_id,
                    registration_id=root_id,
                    attempt_id=attempt_id,
                    task_id=c.owner_id,
                    evidence_id=evidence_id,
                    raw_artifact_id=raw_id,
                    raw_artifact_version=1,
                    raw_checksum=sha,
                    raw_link_id=raw_link,
                    body=proof.model_dump(mode="json"),
                    checksum=payload_checksum(proof.model_dump(mode="json")),
                    created_by=c.actor_principal_id,
                    created_at=now,
                )
            )
        self.evidence[evidence_id] = EvidenceRecord(
            evidence_id,
            c.scope.tenant_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            CAPABILITY_RESULT_KIND,
            CAPABILITY_RESULT_SOURCE,
            str(identity),
            descriptor.implementation_digest,
            now,
            checksum,
            "verified",
            doc.model_dump(mode="json"),
            1,
            c.actor_principal_id,
            str(c.correlation_id),
            c.correlation_id.hex,
            now,
        )
        f.add(
            ArtifactEvidenceLink(
                id=link_id,
                tenant_id=c.scope.tenant_id,
                artifact_id=output_id,
                artifact_version=1,
                evidence_id=evidence_id,
                status="active",
                created_by=c.actor_principal_id,
                created_at=now,
            )
        )
        result = result_model(
            id=identity,
            tenant_id=c.scope.tenant_id,
            registration_id=root_id,
            attempt_id=attempt_id,
            task_id=c.owner_id,
            output_artifact_id=output_id,
            output_artifact_version=1,
            output_checksum=sha,
            evidence_id=evidence_id,
            link_id=link_id,
            body=doc.model_dump(mode="json"),
            checksum=checksum,
            created_by=c.actor_principal_id,
            created_at=now,
        )
        f.add(result)
        return result, root


async def output_fixture(
    monkeypatch: pytest.MonkeyPatch,
    *,
    document: bool = False,
    selected_actions: tuple[str, ...] | None = None,
) -> OutputFixture:
    f = await call_fixture(
        monkeypatch,
        document=document,
        dependent=True,
        selected_actions=(*ACTIONS, "evidence:read", "execution:read")
        if selected_actions is None
        else selected_actions,
    )
    out = OutputFixture(f)
    source = await f.f.writer._source.read(f.f.request)
    producer = TaskAgentStepRequest(
        decision=f.f.request.decision,
        step=TaskAgentStep(step_key="first", capability=f.f.f.d.skill, tool_operations=1),
    )
    out.parameters = cast(
        FileInspectionInput | DocumentCitationInput | DocumentFactsInput,
        source.decision.materialize("first", {}),
    )
    chain = f.f.f.chain
    native = TaskAgentNativeAttempt(
        binding=ModelExecutionBinding(
            namespace=chain.namespace,
            workflow_id=chain.workflow_id,
            run_id=chain.current_run_id,
            run_generation=chain.current_generation,
            workflow_type=chain.workflow_type,
            workflow_task_queue=chain.task_queue,
            workflow_build_id=chain.worker_build_id,
        ),
        activity_id="software-producer",
        attempt=1,
        request_checksum=task_step_request_checksum(producer),
    )
    skill_value: FrozenContract
    tool_parameters: FrozenContract
    if isinstance(out.parameters, FileInspectionInput):
        out.tool_value = await FileInspectionGateway(
            out, cast(ArtifactService, f.f.f.d.artifacts)
        ).inspect_file(f.f.f.d.subject, f.f.f.d.tool, out.parameters)
        skill_value = await verify_file(out.parameters, out)
        tool_parameters = out.parameters
    else:
        assert isinstance(out.parameters, (DocumentCitationInput, DocumentFactsInput))
        data = f.f.f.d.m.sources[1]
        out.tool_value = DocumentReadOutput(
            request_key="software-read",
            receipt_id=uuid4(),
            service_version="gridcrew.synthetic-document-service.v1",
            document_key=out.parameters.document.document_key,
            document_version=out.parameters.document.document_version,
            checksum=data.checksum,
            media_type="text/plain" if data.media_type == "text/plain" else "application/json",
            size_bytes=data.size_bytes,
            content_base64=base64.b64encode(data.content).decode(),
            data_time=datetime.now(UTC),
        )
        skill_value = (
            await cite_document(out.parameters, out)
            if isinstance(out.parameters, DocumentCitationInput)
            else await extract_document_facts(out.parameters, out)
        )
        tool_parameters = out.parameters.document
    child, _ = out.store_result(
        TaskAgentNestedToolRequest(parent=producer, tool=f.f.f.d.tool),
        tool_parameters,
        out.tool_value,
        native,
    )
    out.child = child
    out.result, _ = out.store_result(
        producer, out.parameters, skill_value, native, children=(child.id,)
    )
    out.expected = skill_value
    receipt = TaskAgentReceipt(
        execution_id=out.result.id,
        step_key="first",
        capability=f.f.f.d.skill,
        output=PayloadReference(
            artifact_id=out.result.output_artifact_id,
            artifact_version=1,
            checksum=out.result.output_checksum,
        ),
        evidence_id=out.result.evidence_id,
        evidence_checksum=out.result.checksum,
        tool_operations=1,
    )
    f.f.request = f.f.request.model_copy(update={"dependencies": (receipt,)})
    return out
