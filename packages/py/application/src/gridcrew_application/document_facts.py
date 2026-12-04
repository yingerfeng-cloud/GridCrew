"""Deterministic fact extraction from one governed, checksum-exact document Tool result."""

import base64
import binascii
import hashlib
from typing import Protocol

from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.document_facts import (
    DocumentFactsInput,
    DocumentFactsOutput,
    DocumentFactValue,
    canonical_document_fact,
)
from gridcrew_contracts.json_values import decode_json
from pydantic import JsonValue


class DocumentFactsError(ValueError):
    pass


class DocumentFactsTools(Protocol):
    async def read_document(self, request: DocumentReadInput) -> DocumentReadOutput: ...


def _field(value: JsonValue, locator: str) -> JsonValue:
    if locator == "$record_count":
        records = value.get("records") if isinstance(value, dict) else value
        if not isinstance(records, list):
            raise DocumentFactsError("document_record_collection_missing")
        return len(records)
    for segment in locator.split("."):
        if isinstance(value, dict) and segment in value:
            value = value[segment]
        elif isinstance(value, list) and segment.isascii() and segment.isdecimal():
            index = int(segment)
            if str(index) != segment or index >= len(value):
                raise DocumentFactsError("document_fact_path_missing")
            value = value[index]
        else:
            raise DocumentFactsError("document_fact_path_missing")
    return value


async def extract_document_facts(
    request: DocumentFactsInput, tools: DocumentFactsTools
) -> DocumentFactsOutput:
    request = DocumentFactsInput.model_validate_json(request.model_dump_json(), strict=True)
    result = await tools.read_document(request.document)
    result = DocumentReadOutput.model_validate_json(result.model_dump_json(), strict=True)
    try:
        content = base64.b64decode(result.content_base64, validate=True)
        content.decode("utf-8", errors="strict")
    except (ValueError, binascii.Error, UnicodeError):
        raise DocumentFactsError("document_fact_source_encoding") from None
    if (
        (result.document_key, result.document_version, result.checksum)
        != (
            request.document.document_key,
            request.document.document_version,
            request.document.expected_checksum,
        )
        or len(content) != result.size_bytes
        or hashlib.sha256(content).hexdigest() != result.checksum
    ):
        raise DocumentFactsError("document_fact_source_mismatch")
    parsed: JsonValue = None
    needs_json = any(p not in {"$sha256", "$byte_length"} for p in request.locators)
    if needs_json:
        if result.media_type != "application/json":
            raise DocumentFactsError("document_facts_require_json")
        parsed = decode_json(content, max_bytes=65536)
    facts = []
    for locator in request.locators:
        value: JsonValue
        if locator == "$sha256":
            value = result.checksum
        elif locator == "$byte_length":
            value = len(content)
        else:
            value = _field(parsed, locator)
        facts.append(DocumentFactValue(locator=locator, value_json=canonical_document_fact(value)))
    return DocumentFactsOutput(
        document_key=result.document_key,
        document_version=result.document_version,
        checksum=result.checksum,
        media_type=result.media_type,
        size_bytes=result.size_bytes,
        receipt_id=result.receipt_id,
        service_version=result.service_version,
        data_time=result.data_time,
        facts=tuple(facts),
    )
