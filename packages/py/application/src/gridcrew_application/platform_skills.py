"""Deterministic real skill handlers over governed tools, without I/O or task authority."""

from __future__ import annotations

import base64
import binascii
import hashlib
from typing import Protocol

from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.platform_skills import (
    DocumentCitationInput,
    DocumentCitationOutput,
    FileInspectionInput,
    FileInspectionOutput,
    FileVerificationOutput,
    VerificationCheck,
)


class PlatformSkillError(ValueError):
    pass


class PlatformSkillTools(Protocol):
    async def inspect_file(self, request: FileInspectionInput) -> FileInspectionOutput: ...
    async def read_document(self, request: DocumentReadInput) -> DocumentReadOutput: ...


async def verify_file(
    request: FileInspectionInput, tools: PlatformSkillTools
) -> FileVerificationOutput:
    result = await tools.inspect_file(request)
    if (
        result.artifact != request.artifact
        or result.size_bytes != request.expected_size_bytes
        or result.media_type != request.expected_media_type
        or (result.media_type == "application/json" and result.json_valid is not True)
        or (result.media_type == "text/plain" and result.json_valid is not None)
    ):
        raise PlatformSkillError("file_tool_receipt_mismatch")
    checks: tuple[VerificationCheck, ...] = ("version", "sha256", "size", "media_type", "utf8")
    if result.media_type == "application/json":
        checks = (*checks, "json")
    return FileVerificationOutput(
        artifact=result.artifact,
        media_type=result.media_type,
        size_bytes=result.size_bytes,
        line_count=result.line_count,
        checks=checks,
    )


async def cite_document(
    request: DocumentCitationInput, tools: PlatformSkillTools
) -> DocumentCitationOutput:
    if request.end_line < request.start_line or request.end_line - request.start_line >= 64:
        raise PlatformSkillError("citation_line_range")
    result = await tools.read_document(request.document)
    try:
        content = base64.b64decode(result.content_base64, validate=True)
        text = content.decode("utf-8", errors="strict")
    except (ValueError, binascii.Error, UnicodeError):
        raise PlatformSkillError("citation_source_encoding") from None
    if (
        result.document_key != request.document.document_key
        or result.document_version != request.document.document_version
        or result.checksum != request.document.expected_checksum
        or len(content) != result.size_bytes
        or hashlib.sha256(content).hexdigest() != result.checksum
    ):
        raise PlatformSkillError("citation_source_mismatch")
    lines = text.splitlines()
    if request.end_line > len(lines):
        raise PlatformSkillError("citation_line_range")
    excerpt = "\n".join(lines[request.start_line - 1 : request.end_line])
    if not excerpt or len(excerpt) > 2000:
        raise PlatformSkillError("citation_excerpt_limit")
    return DocumentCitationOutput(
        document_key=result.document_key,
        document_version=result.document_version,
        checksum=result.checksum,
        start_line=request.start_line,
        end_line=request.end_line,
        excerpt=excerpt,
        receipt_id=result.receipt_id,
        service_version=result.service_version,
        data_time=result.data_time,
    )
