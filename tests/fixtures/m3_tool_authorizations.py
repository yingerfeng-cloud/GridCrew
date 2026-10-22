"""Actual document dispatch, IAM and private writer; only SQL/native/blob ports are doubles."""

from dataclasses import dataclass
from typing import cast

import pytest
from gridcrew_application.task_document_tools import DocumentToolDispatch
from gridcrew_application.task_file_tools import FileToolRequest
from gridcrew_contracts.tool_authorizations import (
    DocumentToolAuthorizationDocument,
    ToolAuthorizationEnvelope,
)
from gridcrew_persistence.document_tool_dispatches import SqlDocumentToolDispatches
from gridcrew_persistence.models import Evidence
from gridcrew_persistence.tool_authorizations import KIND

from tests.fixtures.m3_capability_calls import CallFixture
from tests.fixtures.m3_document_calls import document_call_fixture, request_for


@dataclass
class ToolAuthorizationFixture:
    f: CallFixture
    authority: SqlDocumentToolDispatches
    request: FileToolRequest
    dispatch: DocumentToolDispatch

    @property
    def evidence(self) -> Evidence:
        rows = [r for r in self.f.f.rows.get(Evidence, []) if r.source_kind == KIND]
        assert len(rows) == 1
        return cast(Evidence, rows[0])

    @property
    def document(self) -> DocumentToolAuthorizationDocument:
        return DocumentToolAuthorizationDocument.model_validate(self.evidence.verification_details)

    @property
    def envelope(self) -> ToolAuthorizationEnvelope:
        return ToolAuthorizationEnvelope.model_validate_json(
            self.f.f.f.blobs.data[self.document.object_key]
        )


async def tool_authorization_fixture(
    monkeypatch: pytest.MonkeyPatch, *, nested: bool = False, authorize: bool = True
) -> ToolAuthorizationFixture:
    f, authority, _ = await document_call_fixture(monkeypatch, nested=nested)
    request = request_for(f, nested)
    dispatch = await authority.claim(request)
    result = ToolAuthorizationFixture(f, authority, request, dispatch)
    if authorize:
        await authority.authorize_send(dispatch)
    return result
