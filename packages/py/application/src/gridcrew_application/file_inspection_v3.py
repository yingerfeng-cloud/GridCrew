"""V3 deterministic facts from one governed download, with DocumentFacts path/value limits."""

from typing import Protocol

from gridcrew_contracts.document_facts import DocumentFactValue, canonical_document_fact
from gridcrew_contracts.file_inspection_v3 import (
    FileInspectionInputV3,
    FileInspectionOutputV3,
    FileVerificationOutputV3,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.platform_skills import VerificationCheck
from pydantic import JsonValue

from gridcrew_application.document_facts import DocumentFactsError, _field
from gridcrew_application.platform_skills import PlatformSkillError


def inspect_file_bytes_v3(request: FileInspectionInputV3, content: bytes) -> FileInspectionOutputV3:
    """Called only after the Gateway or independent reader verifies metadata and checksum."""
    text = content.decode("utf-8", errors="strict")
    parsed: JsonValue = None
    count = None
    if request.expected_media_type == "application/json":
        parsed = decode_json(content, max_bytes=65536)
        records = parsed.get("records") if isinstance(parsed, dict) else parsed
        if isinstance(records, list):
            count = len(records)
    elif any(path not in {"$sha256", "$byte_length"} for path in request.locators):
        raise DocumentFactsError("document_facts_require_json")
    facts = []
    for locator in request.locators:
        value: JsonValue
        if locator == "$sha256":
            value = request.artifact.checksum
        elif locator == "$byte_length":
            value = len(content)
        else:
            value = _field(parsed, locator)
        facts.append(DocumentFactValue(locator=locator, value_json=canonical_document_fact(value)))
    return FileInspectionOutputV3(
        artifact=request.artifact,
        media_type=request.expected_media_type,
        size_bytes=len(content),
        character_count=len(text),
        line_count=max(1, len(text.splitlines())),
        json_valid=True if request.expected_media_type == "application/json" else None,
        record_count=count,
        facts=tuple(facts),
    )


class FileVerificationToolsV3(Protocol):
    async def inspect_file(self, request: FileInspectionInputV3) -> FileInspectionOutputV3: ...


async def verify_file_v3(
    request: FileInspectionInputV3, tools: FileVerificationToolsV3
) -> FileVerificationOutputV3:
    request = FileInspectionInputV3.model_validate_json(request.model_dump_json(), strict=True)
    result = await tools.inspect_file(request)
    if type(result) is not FileInspectionOutputV3:
        raise PlatformSkillError("file_v3_tool_receipt_mismatch")
    result = FileInspectionOutputV3.model_validate_json(result.model_dump_json(), strict=True)
    if (
        result.artifact != request.artifact
        or result.size_bytes != request.expected_size_bytes
        or result.media_type != request.expected_media_type
        or tuple(f.locator for f in result.facts) != request.locators
    ):
        raise PlatformSkillError("file_v3_tool_receipt_mismatch")
    checks: tuple[VerificationCheck, ...] = ("version", "sha256", "size", "media_type", "utf8")
    if result.media_type == "application/json":
        checks = (*checks, "json")
    return FileVerificationOutputV3(
        artifact=result.artifact,
        media_type=result.media_type,
        size_bytes=result.size_bytes,
        line_count=result.line_count,
        checks=checks,
        record_count=result.record_count,
        facts=result.facts,
    )
