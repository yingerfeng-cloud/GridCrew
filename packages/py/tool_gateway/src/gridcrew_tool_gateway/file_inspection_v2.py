"""Real bounded file inspection V2; no model-supplied or fixture-derived facts."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime
from importlib.resources import files

from gridcrew_application import ArtifactService, AuthorizationSubject
from gridcrew_application.artifacts import ArtifactReadBoundary, ArtifactReadCheck
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.task_file_tools import FileToolRequest
from gridcrew_application.task_file_tools_v2 import (
    FileToolObservationV2,
    TaskFileToolAuthorityV2,
    TaskFileToolResultsV2,
)
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.file_inspection_v2 import (
    FILE_SKILL_BINDING_V2,
    FILE_TOOL_BINDING_V2,
    FileInspectionOutputV2,
    FileVerificationOutputV2,
)
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from gridcrew_contracts.platform_skills import FileInspectionInput
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest, TaskAgentReceipt
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.registry import DeploymentBinding

from gridcrew_tool_gateway.platform_tools import PlatformToolAuthority, PlatformToolError


def file_inspection_v2_bindings() -> tuple[DeploymentBinding, ...]:
    sources = [
        {
            "path": path,
            "sha256": hashlib.sha256(files(package).joinpath(name).read_bytes()).hexdigest(),
        }
        for package, name, path in (
            ("gridcrew_contracts", "file_inspection_v2.py", "contracts/file_inspection_v2.py"),
            (
                "gridcrew_contracts",
                "file_tool_dispatches_v2.py",
                "contracts/file_tool_dispatches_v2.py",
            ),
            ("gridcrew_application", "file_inspection_v2.py", "application/file_inspection_v2.py"),
            ("gridcrew_application", "task_file_tools_v2.py", "application/task_file_tools_v2.py"),
            ("gridcrew_tool_gateway", "file_inspection_v2.py", "gateway/file_inspection_v2.py"),
        )
    ]
    return tuple(
        DeploymentBinding(
            kind,
            key,
            payload_checksum({"binding_id": key, "sources": sources}),
            payload_checksum(FileInspectionInput.model_json_schema()),
            payload_checksum(output.model_json_schema()),
        )
        for kind, key, output in (
            (AssetKind.TOOL, FILE_TOOL_BINDING_V2, FileInspectionOutputV2),
            (AssetKind.SKILL, FILE_SKILL_BINDING_V2, FileVerificationOutputV2),
        )
    )


def file_inspection_v2_dependency_requirements() -> dict[
    tuple[AssetKind, str], tuple[tuple[AssetKind, str], ...]
]:
    return {(AssetKind.SKILL, FILE_SKILL_BINDING_V2): ((AssetKind.TOOL, FILE_TOOL_BINDING_V2),)}


def _binding() -> DeploymentBinding:
    return next(b for b in file_inspection_v2_bindings() if b.binding_id == FILE_TOOL_BINDING_V2)


class FileInspectionGatewayV2:
    def __init__(self, authority: PlatformToolAuthority, artifacts: ArtifactService) -> None:
        self._authority, self._artifacts = authority, artifacts

    async def inspect_file(
        self,
        subject: AuthorizationSubject,
        tool: AssetVersionContract,
        request: FileInspectionInput,
    ) -> FileInspectionOutputV2:
        digest = payload_checksum(request.model_dump(mode="json"))
        permit = await self._authority.require_diagnostic_tool(subject, tool, digest)
        binding = _binding()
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
        return await _inspect_file_v2(self._artifacts, subject, request, bounded=False)


class TaskFileInspectionGatewayV2:
    def __init__(self, authority: TaskFileToolAuthorityV2, artifacts: ArtifactService) -> None:
        self._authority, self._artifacts = authority, artifacts

    async def execute(self, request: FileToolRequest) -> FileToolObservationV2:
        dispatch = await self._authority.claim(request)
        document = dispatch.document
        binding = _binding()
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
            await self._authority.validate(dispatch)

            async def before_read(check: ArtifactReadCheck) -> None:
                await self._authority.authorize_read(dispatch, check)

            output = await _inspect_file_v2(
                self._artifacts,
                dispatch.subject,
                document.parameters,
                bounded=True,
                before_read=before_read,
            )
        return FileToolObservationV2(dispatch, output, datetime.now(UTC))

    async def execute_and_publish(
        self, request: FileToolRequest, results: TaskFileToolResultsV2
    ) -> TaskAgentReceipt:
        previous = await results.reuse(request)
        if previous is not None:
            return previous
        await results.capture(await self.execute(request))
        recorded = await results.reuse(request)
        if recorded is None:
            raise PlatformToolError("task_file_result_missing_after_publication")
        return recorded


async def _inspect_file_v2(
    artifacts: ArtifactService,
    subject: AuthorizationSubject,
    request: FileInspectionInput,
    *,
    bounded: bool,
    before_read: ArtifactReadBoundary | None = None,
) -> FileInspectionOutputV2:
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
    record_count = None
    try:
        text = downloaded.content.decode("utf-8", errors="strict")
        if request.expected_media_type == "application/json":
            value = decode_json(downloaded.content, max_bytes=65536)
            records = value.get("records") if isinstance(value, dict) else value
            if isinstance(records, list):
                record_count = len(records)
    except (UnicodeError, JsonShapeError):
        raise PlatformToolError("artifact_content_contract") from None
    return FileInspectionOutputV2(
        artifact=request.artifact,
        media_type=request.expected_media_type,
        size_bytes=len(downloaded.content),
        character_count=len(text),
        line_count=max(1, len(text.splitlines())),
        json_valid=True if request.expected_media_type == "application/json" else None,
        record_count=record_count,
    )
