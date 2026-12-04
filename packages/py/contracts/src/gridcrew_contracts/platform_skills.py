"""Bounded file verification and source-exact citation contracts for platform skills/tools."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey, PayloadReference
from gridcrew_contracts.document_connector import DocumentReadInput

FILE_SKILL_BINDING = "gridcrew.m3.file.verify.skill.v1"
CITATION_SKILL_BINDING = "gridcrew.m3.document.cite.skill.v1"

VerificationCheck = Literal["version", "sha256", "size", "media_type", "utf8", "json"]


class FileInspectionInput(FrozenContract):
    artifact: PayloadReference
    expected_media_type: Literal["text/plain", "application/json"]
    expected_size_bytes: Annotated[int, Field(strict=True, ge=1, le=65536)]


class FileInspectionOutput(FrozenContract):
    artifact: PayloadReference
    media_type: Literal["text/plain", "application/json"]
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=65536)]
    character_count: Annotated[int, Field(strict=True, ge=1, le=65536)]
    line_count: Annotated[int, Field(strict=True, ge=1, le=65536)]
    json_valid: Annotated[bool, Field(strict=True)] | None = None


class FileVerificationOutput(FrozenContract):
    artifact: PayloadReference
    result: Literal["verified"] = "verified"
    media_type: Literal["text/plain", "application/json"]
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=65536)]
    line_count: Annotated[int, Field(strict=True, ge=1, le=65536)]
    checks: tuple[VerificationCheck, ...] = Field(min_length=5, max_length=6)


class DocumentCitationInput(FrozenContract):
    document: DocumentReadInput
    start_line: Annotated[int, Field(strict=True, ge=1, le=65536)]
    end_line: Annotated[int, Field(strict=True, ge=1, le=65536)]


class DocumentCitationOutput(FrozenContract):
    document_key: LogicalKey
    document_version: Annotated[int, Field(strict=True, ge=1, le=2147483647)]
    checksum: Checksum
    start_line: Annotated[int, Field(strict=True, ge=1, le=65536)]
    end_line: Annotated[int, Field(strict=True, ge=1, le=65536)]
    excerpt: Annotated[str, Field(min_length=1, max_length=2000)]
    receipt_id: UUID
    service_version: Literal["gridcrew.synthetic-document-service.v1"]
    data_time: AwareDatetime
