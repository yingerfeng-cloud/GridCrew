"""Actual publication producers with explicit SQL/blob/native/fake HTTP boundaries."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

import pytest
from gridcrew_application.capability_identity import capability_operation_id
from gridcrew_contracts.document_publications import DocumentPublicationIntent
from gridcrew_contracts.publication_authorizations import (
    PUBLICATION_AUTHORIZATION_KIND,
    PublicationAuthorizationDocument,
    PublicationAuthorizationEnvelope,
)
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_contracts.task_publication_dispatches import (
    PUBLICATION_SEND_OPERATION,
    TaskPublicationSendDocument,
)
from gridcrew_contracts.task_publication_previews import (
    TaskPublicationPreviewDispatch,
    TaskPublicationPreviewRequest,
)
from gridcrew_persistence.models import ActivityOperation, Evidence
from gridcrew_tool_gateway import document_publications as gateway

from tests.fixtures.m3_publication_execution import PublicationExecutionFixture
from tests.fixtures.m3_publication_transport import ServiceTransportDouble


def receipt(operation: ActivityOperation) -> dict[str, object]:
    assert operation.external_receipt is not None
    return operation.external_receipt


@dataclass
class PublicationAuthorizationFixture:
    f: PublicationExecutionFixture
    transport: ServiceTransportDouble
    phase: Literal["preview", "lookup", "write"]

    @property
    def request(self) -> TaskPublicationPreviewRequest | TaskAgentStepRequest:
        return self.f.p.request if self.phase == "preview" else self.f.request

    @property
    def dispatch(self) -> TaskPublicationPreviewDispatch | TaskPublicationSendDocument:
        if self.phase == "preview":
            operation = self.f.base.subject_operations[self.f.p.request.operation_id]
            return TaskPublicationPreviewDispatch.model_validate(receipt(operation)["dispatch"])
        rows = [
            row
            for row in self.f.base.subject_operations.values()
            if row.operation_type == PUBLICATION_SEND_OPERATION
        ]
        return next(
            sent
            for row in rows
            if (sent := TaskPublicationSendDocument.model_validate(receipt(row)["dispatch"])).phase
            == self.phase
        )

    @property
    def intent(self) -> DocumentPublicationIntent:
        if self.phase == "preview":
            sent = self.dispatch
            assert isinstance(sent, TaskPublicationPreviewDispatch)
            return sent.intent
        operation = self.f.base.subject_operations[capability_operation_id(self.f.request)]
        return DocumentPublicationIntent.model_validate(receipt(operation)["intent"])

    @property
    def write_checksum(self) -> str | None:
        if self.phase == "preview":
            return None
        operation = self.f.base.subject_operations[capability_operation_id(self.f.request)]
        value = receipt(operation)["write_checksum"]
        assert isinstance(value, str)
        return value

    @property
    def evidence(self) -> Evidence:
        return cast(
            Evidence,
            next(
                row
                for row in self.f.database.rows[Evidence]
                if row.source_kind == PUBLICATION_AUTHORIZATION_KIND
                and row.verification_details["physical_phase"] == self.phase
            ),
        )

    @property
    def document(self) -> PublicationAuthorizationDocument:
        return PublicationAuthorizationDocument.model_validate(self.evidence.verification_details)

    @property
    def envelope(self) -> PublicationAuthorizationEnvelope:
        return PublicationAuthorizationEnvelope.model_validate_json(
            self.f.p.blobs.data[self.document.object_key][0]
        )

    async def authorize(self) -> None:
        if self.phase == "preview":
            await self.f.p.executor.execute(self.f.p.request)
        else:
            await self.f.executor.execute(self.f.request)


async def publication_authorization_fixture(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    phase: Literal["preview", "lookup", "write"] = "preview",
    authorize: bool = True,
) -> PublicationAuthorizationFixture:
    f = await PublicationExecutionFixture.create(monkeypatch)
    transport = ServiceTransportDouble(tmp_path / "publication-service")
    monkeypatch.setattr(gateway, "_http", transport)
    value = PublicationAuthorizationFixture(f, transport, phase)
    if phase != "preview":
        await f.p.executor.execute(f.p.request)
        await f.approved()
        await f.store.prepare(f.request)
    if authorize:
        await value.authorize()
    return value
