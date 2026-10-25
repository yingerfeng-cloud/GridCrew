"""Real read-only tools and skill binding catalog; no enterprise lifecycle state."""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from typing import Protocol

from gridcrew_application import ActorContext, ArtifactService, AuthorizationSubject
from gridcrew_application.artifacts import ArtifactReadBoundary, ArtifactReadCheck
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.connector_targets import DOCUMENT_CONNECTOR_BINDING
from gridcrew_application.platform_skills import cite_document, verify_file
from gridcrew_application.task_file_tools import (
    FileToolObservation,
    FileToolRequest,
    TaskFileToolAuthority,
    TaskFileToolResults,
)
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.document_connector import (
    ConnectorDiagnosticReadRequest,
    DocumentReadInput,
    DocumentReadOutput,
)
from gridcrew_contracts.document_tool_dispatches import (
    DOCUMENT_TOOL_BINDING as DOCUMENT_TOOL_BINDING,
)
from gridcrew_contracts.file_tool_dispatches import FILE_TOOL_BINDING as FILE_TOOL_BINDING
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from gridcrew_contracts.platform_skills import (
    CITATION_SKILL_BINDING as CITATION_SKILL_BINDING,
)
from gridcrew_contracts.platform_skills import (
    FILE_SKILL_BINDING as FILE_SKILL_BINDING,
)
from gridcrew_contracts.platform_skills import (
    DocumentCitationInput,
    DocumentCitationOutput,
    FileInspectionInput,
    FileInspectionOutput,
    FileVerificationOutput,
)
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest, TaskAgentReceipt
from gridcrew_domain.assembly import (
    AssetKind,
    AssetVersionReference,
    DependencyDescriptor,
    payload_checksum,
)
from gridcrew_domain.registry import DeploymentBinding

from gridcrew_tool_gateway.document_connector import ReadOnlyDocumentGateway


def platform_dependency_requirements() -> dict[
    tuple[AssetKind, str], tuple[tuple[AssetKind, str], ...]
]:
    return {
        (AssetKind.TOOL, DOCUMENT_TOOL_BINDING): (
            (AssetKind.CONNECTOR, DOCUMENT_CONNECTOR_BINDING),
        ),
        (AssetKind.SKILL, FILE_SKILL_BINDING): ((AssetKind.TOOL, FILE_TOOL_BINDING),),
        (AssetKind.SKILL, CITATION_SKILL_BINDING): ((AssetKind.TOOL, DOCUMENT_TOOL_BINDING),),
    }


class PlatformToolError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class PlatformToolPermit:
    context: ActorContext
    tool: DependencyDescriptor
    request_digest: str


class PlatformToolAuthority(Protocol):
    async def require_diagnostic_tool(
        self, subject: AuthorizationSubject, tool: AssetVersionContract, request_digest: str
    ) -> PlatformToolPermit: ...


@dataclass(frozen=True, slots=True)
class PlatformSkillPermit:
    context: ActorContext
    skill: DependencyDescriptor
    tools: tuple[AssetVersionReference, ...]
    request_digest: str


class PlatformSkillAuthority(Protocol):
    async def require_diagnostic_skill(
        self, subject: AuthorizationSubject, skill: AssetVersionContract, request_digest: str
    ) -> PlatformSkillPermit: ...


def platform_bindings() -> tuple[DeploymentBinding, ...]:
    contracts = files("gridcrew_contracts")
    application = files("gridcrew_application")
    gateway = files("gridcrew_tool_gateway")
    shared = [
        {"path": name, "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
        for name, source in (
            ("contracts/platform_skills.py", contracts.joinpath("platform_skills.py")),
            ("application/platform_skills.py", application.joinpath("platform_skills.py")),
            ("application/task_file_tools.py", application.joinpath("task_file_tools.py")),
            ("contracts/file_tool_dispatches.py", contracts.joinpath("file_tool_dispatches.py")),
            ("gateway/platform_tools.py", gateway.joinpath("platform_tools.py")),
            ("gateway/task_document_gateway.py", gateway.joinpath("task_document_gateway.py")),
            ("application/task_document_tools.py", application.joinpath("task_document_tools.py")),
            (
                "contracts/document_tool_dispatches.py",
                contracts.joinpath("document_tool_dispatches.py"),
            ),
        )
    ]
    configurations = (
        (AssetKind.TOOL, FILE_TOOL_BINDING, FileInspectionInput, FileInspectionOutput),
        (AssetKind.TOOL, DOCUMENT_TOOL_BINDING, DocumentReadInput, DocumentReadOutput),
        (AssetKind.SKILL, FILE_SKILL_BINDING, FileInspectionInput, FileVerificationOutput),
        (AssetKind.SKILL, CITATION_SKILL_BINDING, DocumentCitationInput, DocumentCitationOutput),
    )
    return tuple(
        DeploymentBinding(
            kind,
            key,
            payload_checksum({"binding_id": key, "sources": shared}),
            payload_checksum(input_type.model_json_schema()),
            payload_checksum(output_type.model_json_schema()),
        )
        for kind, key, input_type, output_type in configurations
    )


def _binding(key: str) -> DeploymentBinding:
    return next(value for value in platform_bindings() if value.binding_id == key)


async def _require(
    authority: PlatformToolAuthority,
    subject: AuthorizationSubject,
    tool: AssetVersionContract,
    key: str,
    request: object,
) -> None:
    digest = payload_checksum(request)
    permit = await authority.require_diagnostic_tool(subject, tool, digest)
    binding = _binding(key)
    if (
        permit.context.tenant_id != subject.tenant_id
        or permit.context.principal_id != subject.principal_id
        or permit.context.actor_type != subject.actor_type
        or permit.context.authentication_method != subject.authentication_method
        or permit.tool.reference != asset_reference_from_contract(tool)
        or permit.request_digest != digest
        or permit.tool.binding_id != binding.binding_id
        or permit.tool.implementation_digest != binding.implementation_digest
        or permit.tool.input_schema_checksum != binding.input_schema_checksum
        or permit.tool.output_schema_checksum != binding.output_schema_checksum
    ):
        raise PlatformToolError("tool_authorization_witness_mismatch")


class FileInspectionGateway:
    def __init__(self, authority: PlatformToolAuthority, artifacts: ArtifactService) -> None:
        self._authority, self._artifacts = authority, artifacts

    async def inspect_file(
        self,
        subject: AuthorizationSubject,
        tool: AssetVersionContract,
        request: FileInspectionInput,
    ) -> FileInspectionOutput:
        await _require(
            self._authority, subject, tool, FILE_TOOL_BINDING, request.model_dump(mode="json")
        )
        return await _inspect_file(self._artifacts, subject, request, bounded=False)


class TaskFileInspectionGateway:
    """Only a fresh persistent dispatch can reach actual file bytes.

    Observations are internal; they are not a published receipt or Task completion.
    A timeout/cancellation keeps the dispatch fact and cannot reopen this attempt.
    """

    def __init__(self, authority: TaskFileToolAuthority, artifacts: ArtifactService) -> None:
        self._authority, self._artifacts = authority, artifacts

    async def execute(self, request: FileToolRequest) -> FileToolObservation:
        dispatch = await self._authority.claim(request)
        document = dispatch.document
        binding = _binding(FILE_TOOL_BINDING)
        parent = request.parent if isinstance(request, TaskAgentNestedToolRequest) else request
        capability = (
            request.tool
            if isinstance(request, TaskAgentNestedToolRequest)
            else parent.step.capability
        )
        if (
            dispatch.request != request
            or document.capability != capability
            or document.actor_principal_id != dispatch.subject.principal_id
            or parent.decision.inputs.context.scope.tenant_id != dispatch.subject.tenant_id
            or document.task_id != parent.decision.inputs.context.owner_id
            or document.binding_id != binding.binding_id
            or document.implementation_digest != binding.implementation_digest
            or document.output_schema_checksum != binding.output_schema_checksum
            or document.parameter_checksum
            != payload_checksum(document.parameters.model_dump(mode="json"))
        ):
            raise PlatformToolError("task_file_dispatch_witness_mismatch")
        async with asyncio.timeout(document.timeout_seconds):
            # Recheck current source, native attempt and all selected permissions after commit.
            await self._authority.validate(dispatch)

            async def before_read(check: ArtifactReadCheck) -> None:
                await self._authority.authorize_read(dispatch, check)

            output = await _inspect_file(
                self._artifacts,
                dispatch.subject,
                document.parameters,
                bounded=True,
                before_read=before_read,
            )
        return FileToolObservation(dispatch, output, datetime.now(UTC))

    async def execute_and_publish(
        self, request: FileToolRequest, results: TaskFileToolResults
    ) -> TaskAgentReceipt:
        previous = await results.reuse(request)
        if previous is not None:
            return previous
        await results.capture(await self.execute(request))
        # Preserve late facts, but only a fresh authorized read may return a usable
        # receipt to the current Activity. Temporal still decides application.
        recorded = await results.reuse(request)
        if recorded is None:
            raise PlatformToolError("task_file_result_missing_after_publication")
        return recorded


async def _inspect_file(
    artifacts: ArtifactService,
    subject: AuthorizationSubject,
    request: FileInspectionInput,
    *,
    bounded: bool,
    before_read: ArtifactReadBoundary | None = None,
) -> FileInspectionOutput:
    artifact = await artifacts.get_artifact(subject, request.artifact.artifact_id)
    if artifact.status != "active":
        raise PlatformToolError("artifact_unavailable")
    versions = await artifacts.list_versions(subject, artifact.id)
    version = next((v for v in versions if v.version == request.artifact.artifact_version), None)
    if (
        version is None
        or version.scan_status not in {"not_scanned", "clean"}
        or version.storage_status != "available"
        or version.size_bytes != request.expected_size_bytes
        or version.checksum != request.artifact.checksum
        or version.media_type != request.expected_media_type
    ):
        raise PlatformToolError("artifact_reference_mismatch")
    downloaded = (
        await artifacts.download_bounded(
            subject,
            artifact.id,
            version.version,
            max_bytes=request.expected_size_bytes,
            before_read=before_read,
        )
        if bounded
        else await artifacts.download(subject, artifact.id, version.version)
    )
    if (
        downloaded.size_bytes != request.expected_size_bytes
        or len(downloaded.content) != request.expected_size_bytes
        or downloaded.checksum != request.artifact.checksum
        or downloaded.media_type != request.expected_media_type
        or hashlib.sha256(downloaded.content).hexdigest() != request.artifact.checksum
    ):
        raise PlatformToolError("artifact_content_mismatch")
    try:
        text = downloaded.content.decode("utf-8", errors="strict")
        if request.expected_media_type == "application/json":
            decode_json(downloaded.content, max_bytes=65536)
    except (UnicodeError, JsonShapeError):
        raise PlatformToolError("artifact_content_contract") from None
    return FileInspectionOutput(
        artifact=request.artifact,
        media_type=request.expected_media_type,
        size_bytes=len(downloaded.content),
        character_count=len(text),
        line_count=max(1, len(text.splitlines())),
        json_valid=True if request.expected_media_type == "application/json" else None,
    )


class DocumentReadToolGateway:
    def __init__(
        self, authority: PlatformToolAuthority, connector: ReadOnlyDocumentGateway
    ) -> None:
        self._authority, self._connector = authority, connector

    async def read_document(
        self,
        subject: AuthorizationSubject,
        tool: AssetVersionContract,
        request: ConnectorDiagnosticReadRequest,
    ) -> DocumentReadOutput:
        await _require(
            self._authority, subject, tool, DOCUMENT_TOOL_BINDING, request.model_dump(mode="json")
        )
        return await self._connector.read_document(subject, request)


class DiagnosticSkillTools:
    """Server-bound actor and exact tools, independent of user skill arguments."""

    def __init__(
        self,
        subject: AuthorizationSubject,
        file_gateway: FileInspectionGateway,
        file_tool: AssetVersionContract,
        document_gateway: DocumentReadToolGateway,
        document_tool: AssetVersionContract,
        connector: AssetVersionContract,
        environment: AssetVersionContract,
        operation_key: str,
    ) -> None:
        self._subject, self._file_gateway, self._file_tool = subject, file_gateway, file_tool
        self._document_gateway, self._document_tool = document_gateway, document_tool
        self._connector, self._environment, self._operation_key = (
            connector,
            environment,
            operation_key,
        )

    async def inspect_file(self, request: FileInspectionInput) -> FileInspectionOutput:
        return await self._file_gateway.inspect_file(self._subject, self._file_tool, request)

    async def read_document(self, request: DocumentReadInput) -> DocumentReadOutput:
        return await self._document_gateway.read_document(
            self._subject,
            self._document_tool,
            ConnectorDiagnosticReadRequest(
                operation_key=self._operation_key,
                connector=self._connector,
                environment=self._environment,
                input=request,
            ),
        )

    def bound_reference(self, binding_id: str) -> AssetVersionReference:
        if binding_id == FILE_TOOL_BINDING:
            return asset_reference_from_contract(self._file_tool)
        if binding_id == DOCUMENT_TOOL_BINDING:
            return asset_reference_from_contract(self._document_tool)
        raise PlatformToolError("unknown_bound_tool")

    def actor_matches(self, subject: AuthorizationSubject) -> bool:
        return (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        ) == (
            self._subject.tenant_id,
            self._subject.principal_id,
            self._subject.actor_type,
            self._subject.authentication_method,
        )


class DiagnosticSkillGateway:
    def __init__(self, authority: PlatformSkillAuthority, tools: DiagnosticSkillTools) -> None:
        self._authority, self._tools = authority, tools

    async def _require(
        self,
        subject: AuthorizationSubject,
        skill: AssetVersionContract,
        key: str,
        required_tool: str,
        request: dict[str, object],
    ) -> None:
        digest = payload_checksum(request)
        permit = await self._authority.require_diagnostic_skill(subject, skill, digest)
        binding = _binding(key)
        expected = DependencyDescriptor(
            asset_reference_from_contract(skill),
            binding.binding_id,
            binding.implementation_digest,
            binding.input_schema_checksum,
            binding.output_schema_checksum,
        )
        if (
            permit.skill != expected
            or permit.context.tenant_id != subject.tenant_id
            or permit.context.principal_id != subject.principal_id
            or permit.context.actor_type != subject.actor_type
            or permit.context.authentication_method != subject.authentication_method
            or permit.request_digest != digest
            or not self._tools.actor_matches(subject)
            or self._tools.bound_reference(required_tool) not in permit.tools
        ):
            raise PlatformToolError("skill_authorization_witness_mismatch")

    async def verify_file(
        self,
        subject: AuthorizationSubject,
        skill: AssetVersionContract,
        request: FileInspectionInput,
    ) -> FileVerificationOutput:
        await self._require(
            subject, skill, FILE_SKILL_BINDING, FILE_TOOL_BINDING, request.model_dump(mode="json")
        )
        return await verify_file(request, self._tools)

    async def cite_document(
        self,
        subject: AuthorizationSubject,
        skill: AssetVersionContract,
        request: DocumentCitationInput,
    ) -> DocumentCitationOutput:
        await self._require(
            subject,
            skill,
            CITATION_SKILL_BINDING,
            DOCUMENT_TOOL_BINDING,
            request.model_dump(mode="json"),
        )
        return await cite_document(request, self._tools)
