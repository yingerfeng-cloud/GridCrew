"""Actual File Gateway authorization producer; SQL/native/blob boundaries are software ports."""

from dataclasses import dataclass
from typing import cast

import pytest
from gridcrew_application.artifacts import ArtifactReadCheck
from gridcrew_application.task_file_tools import FileToolDispatch, FileToolRequest
from gridcrew_contracts.file_tool_authorizations import (
    FILE_TOOL_AUTHORIZATION_KIND,
    FileToolAuthorizationDocument,
    FileToolAuthorizationEnvelope,
)
from gridcrew_persistence.models import Evidence

from tests.fixtures.m3_capability_calls import CallFixture
from tests.fixtures.m3_file_results import FileResultFixture, file_result_fixture


@dataclass
class FileAuthorizationFixture:
    f: CallFixture
    files: FileResultFixture
    request: FileToolRequest
    dispatch: FileToolDispatch

    @property
    def evidence(self) -> Evidence:
        rows = [
            r
            for r in self.f.f.rows.get(Evidence, [])
            if r.source_kind == FILE_TOOL_AUTHORIZATION_KIND
        ]
        assert len(rows) == 1
        return cast(Evidence, rows[0])

    @property
    def document(self) -> FileToolAuthorizationDocument:
        return FileToolAuthorizationDocument.model_validate(self.evidence.verification_details)

    @property
    def envelope(self) -> FileToolAuthorizationEnvelope:
        raw, _ = self.files.blobs.data[self.document.object_key]
        return FileToolAuthorizationEnvelope.model_validate_json(raw)

    async def authorize(self) -> None:
        async def before_read(check: ArtifactReadCheck) -> None:
            await self.files.dispatches.authorize_read(self.dispatch, check)

        parameters = self.dispatch.document.parameters
        await self.files.artifacts.download_bounded(
            self.dispatch.subject,
            parameters.artifact.artifact_id,
            parameters.artifact.artifact_version,
            max_bytes=parameters.expected_size_bytes,
            before_read=before_read,
        )


async def file_authorization_fixture(
    monkeypatch: pytest.MonkeyPatch, *, nested: bool = False, authorize: bool = True
) -> FileAuthorizationFixture:
    files = await file_result_fixture(monkeypatch, nested=nested)
    dispatch = await files.dispatches.claim(files.request)
    result = FileAuthorizationFixture(files.f, files, files.request, dispatch)
    if authorize:
        await result.authorize()
    return result
