"""Versioned, source-exact document facts; callers select paths, never provide values."""

import json
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, JsonValue, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey, non_nil_uuid
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentVersion
from gridcrew_contracts.json_values import decode_json

DOCUMENT_FACT_SKILL_BINDING = "gridcrew.m3.document.facts.skill.v1"

FactLocator = Annotated[
    str,
    Field(
        min_length=1,
        max_length=128,
        pattern=r"^(\$(sha256|byte_length|record_count)|[a-zA-Z0-9_][a-zA-Z0-9_-]*(\.[a-zA-Z0-9_][a-zA-Z0-9_-]*)*)$",
    ),
]


def canonical_document_fact(value: JsonValue) -> str:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )


class DocumentFactValue(FrozenContract):
    locator: FactLocator
    value_json: Annotated[str, Field(min_length=1, max_length=8192)]

    @model_validator(mode="after")
    def bounded_canonical_value(self) -> Self:
        value = decode_json(self.value_json, max_bytes=8192)
        if canonical_document_fact(value) != self.value_json:
            raise ValueError("Document facts require canonical bounded JSON values")
        return self


class DocumentFactsInput(FrozenContract):
    document: DocumentReadInput
    locators: tuple[FactLocator, ...] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def unique_paths(self) -> Self:
        if len(set(self.locators)) != len(self.locators) or any(
            len(path.split(".")) > 16 for path in self.locators
        ):
            raise ValueError("Document fact paths must be unique and bounded")
        return self


class DocumentFactsOutput(FrozenContract):
    document_key: LogicalKey
    document_version: DocumentVersion
    checksum: Checksum
    media_type: Literal["text/plain", "application/json"]
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=65536)]
    receipt_id: UUID
    service_version: Literal["gridcrew.synthetic-document-service.v1"]
    data_time: AwareDatetime
    facts: tuple[DocumentFactValue, ...] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def bounded_receipt(self) -> Self:
        non_nil_uuid(self.receipt_id, "receipt_id")
        if (
            len({f.locator for f in self.facts}) != len(self.facts)
            or sum(len(f.value_json.encode("utf-8")) for f in self.facts) > 32768
        ):
            raise ValueError("Document facts must be unique and fit their combined bound")
        return self
