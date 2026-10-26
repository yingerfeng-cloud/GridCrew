"""Deterministic V2 file Skill over its single governed V2 Tool observation."""

from typing import Protocol

from gridcrew_contracts.file_inspection_v2 import FileInspectionOutputV2, FileVerificationOutputV2
from gridcrew_contracts.platform_skills import FileInspectionInput, VerificationCheck

from gridcrew_application.platform_skills import PlatformSkillError


class FileVerificationToolsV2(Protocol):
    async def inspect_file(self, request: FileInspectionInput) -> FileInspectionOutputV2: ...


async def verify_file_v2(
    request: FileInspectionInput, tools: FileVerificationToolsV2
) -> FileVerificationOutputV2:
    result = await tools.inspect_file(request)
    if not isinstance(result, FileInspectionOutputV2):
        raise PlatformSkillError("file_v2_tool_receipt_mismatch")
    # A model_copy is not a validation boundary. Revalidate even a typed caller's value.
    result = FileInspectionOutputV2.model_validate(result.model_dump())
    if (
        result.artifact != request.artifact
        or result.size_bytes != request.expected_size_bytes
        or result.media_type != request.expected_media_type
    ):
        raise PlatformSkillError("file_v2_tool_receipt_mismatch")
    checks: tuple[VerificationCheck, ...] = ("version", "sha256", "size", "media_type", "utf8")
    if result.media_type == "application/json":
        checks = (*checks, "json")
    return FileVerificationOutputV2(
        artifact=result.artifact,
        media_type=result.media_type,
        size_bytes=result.size_bytes,
        line_count=result.line_count,
        checks=checks,
        record_count=result.record_count,
    )
