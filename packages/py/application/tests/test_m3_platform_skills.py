"""Software tool fixtures test result validation only; real I/O is covered separately."""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from gridcrew_application.platform_skills import PlatformSkillError, cite_document, verify_file
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.platform_skills import (
    DocumentCitationInput,
    FileInspectionInput,
    FileInspectionOutput,
)


class FixtureTools:
    def __init__(self, file: FileInspectionOutput, document: DocumentReadOutput) -> None:
        self.file, self.document = file, document
        self.reads = 0

    async def inspect_file(self, request: FileInspectionInput) -> FileInspectionOutput:
        self.reads += 1
        return self.file

    async def read_document(self, request: DocumentReadInput) -> DocumentReadOutput:
        self.reads += 1
        return self.document


def fixture() -> tuple[FileInspectionInput, DocumentCitationInput, FixtureTools]:
    content = b"first line\nsecond line\nthird line\n"
    sha = hashlib.sha256(content).hexdigest()
    file = FileInspectionInput(
        artifact=PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum=sha),
        expected_size_bytes=len(content),
        expected_media_type="text/plain",
    )
    document = DocumentReadOutput(
        request_key="fixture.v1",
        receipt_id=uuid4(),
        service_version="gridcrew.synthetic-document-service.v1",
        document_key="document.v1",
        document_version=1,
        checksum=sha,
        media_type="text/plain",
        size_bytes=len(content),
        content_base64=base64.b64encode(content).decode(),
        data_time=datetime.now(UTC),
    )
    citation = DocumentCitationInput(
        document=DocumentReadInput(
            document_key="document.v1", document_version=1, expected_checksum=sha
        ),
        start_line=2,
        end_line=3,
    )
    tools = FixtureTools(
        FileInspectionOutput(
            artifact=file.artifact,
            media_type="text/plain",
            size_bytes=len(content),
            character_count=len(content),
            line_count=3,
        ),
        document,
    )
    return file, citation, tools


async def test_verified_file_and_exact_source_lines_have_pinned_provenance() -> None:
    file, citation, tools = fixture()
    verified = await verify_file(file, tools)
    quoted = await cite_document(citation, tools)
    assert verified.artifact == file.artifact and verified.checks == (
        "version",
        "sha256",
        "size",
        "media_type",
        "utf8",
    )
    assert quoted.excerpt == "second line\nthird line" and quoted.checksum == file.artifact.checksum
    assert quoted.receipt_id == tools.document.receipt_id and tools.reads == 2


@pytest.mark.parametrize("case", ["version", "size", "media", "json"])
async def test_file_skill_rejects_inconsistent_tool_result(case: str) -> None:
    file, _, tools = fixture()
    if case == "version":
        tools.file = tools.file.model_copy(
            update={"artifact": file.artifact.model_copy(update={"artifact_version": 2})}
        )
    elif case == "size":
        tools.file = tools.file.model_copy(update={"size_bytes": 999})
    elif case == "media":
        tools.file = tools.file.model_copy(update={"media_type": "application/json"})
    else:
        tools.file = tools.file.model_copy(update={"json_valid": True})
    with pytest.raises(PlatformSkillError, match="file_tool_receipt_mismatch"):
        await verify_file(file, tools)


@pytest.mark.parametrize(
    "case", ["range", "out_of_bounds", "content", "version", "encoding", "oversize"]
)
async def test_citation_never_invents_or_truncates_source_evidence(case: str) -> None:
    _, request, tools = fixture()
    if case == "range":
        request = request.model_copy(update={"end_line": 1})
    elif case == "out_of_bounds":
        request = request.model_copy(update={"end_line": 4})
    elif case == "content":
        tools.document = tools.document.model_copy(
            update={"content_base64": base64.b64encode(b"fake").decode()}
        )
    elif case == "version":
        tools.document = tools.document.model_copy(update={"document_version": 2})
    elif case == "encoding":
        tools.document = tools.document.model_copy(update={"content_base64": "####"})
    else:
        content = b"a" * 2001
        sha = hashlib.sha256(content).hexdigest()
        request = request.model_copy(
            update={
                "start_line": 1,
                "end_line": 1,
                "document": request.document.model_copy(update={"expected_checksum": sha}),
            }
        )
        tools.document = tools.document.model_copy(
            update={
                "checksum": sha,
                "size_bytes": len(content),
                "content_base64": base64.b64encode(content).decode(),
            }
        )
    with pytest.raises(PlatformSkillError):
        await cite_document(request, tools)
