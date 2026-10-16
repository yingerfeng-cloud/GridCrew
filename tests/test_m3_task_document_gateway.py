"""Real owned loopback HTTP with formal source/IAM/dispatch; SQL/native remain doubles."""

import asyncio
import base64
import time

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_application.task_document_tools import DocumentToolDispatchPending
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.document_tool_dispatch_models import DocumentToolDispatchRecord
from gridcrew_tool_gateway.document_connector import ConnectorReadError, ConnectorReadPermit
from gridcrew_tool_gateway.task_document_gateway import TaskDocumentReadGateway

from tests.fixtures.m3_document_calls import document_call_fixture, request_for
from tests.integration.m3_document_service import CONTENT, SHA, Service
from tests.integration.m3_document_service import service as service

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("nested", [False, True])
async def test_formal_task_path_reads_real_versioned_bytes_and_keeps_exact_response(
    monkeypatch: pytest.MonkeyPatch, service: Service, nested: bool
) -> None:
    f, authority, _ = await document_call_fixture(
        monkeypatch,
        nested=nested,
        origin=service.origin,
        document=DocumentReadInput(
            document_key="document.v1", document_version=1, expected_checksum=SHA
        ),
    )
    request = request_for(f, nested)
    result = await TaskDocumentReadGateway(authority).execute(request)
    assert base64.b64decode(result.output.content_base64) == CONTENT
    assert DocumentReadOutput.model_validate_json(result.raw_response) == result.output
    assert result.output.request_key == result.dispatch.document.operation_key
    assert len(service.journal) == len(f.f.rows[DocumentToolDispatchRecord]) == 1
    assert service.journal[0] == {
        "method": "GET",
        "path": "/v1/documents/document.v1/versions/1",
        "request_key": result.output.request_key,
    }
    assert "content_base64" not in repr(result) and str(result.dispatch.owner_token) not in repr(
        result
    )
    with pytest.raises(DocumentToolDispatchPending):
        await TaskDocumentReadGateway(authority).execute(request)
    assert len(service.journal) == 1


@pytest.mark.parametrize(
    "mode",
    [
        "redirect",
        "http_failure",
        "request_key",
        "document_key",
        "document_version",
        "checksum",
        "content_checksum",
        "size",
        "base64",
        "schema",
        "duplicate_key",
        "content_type",
        "encoding",
        "oversize",
    ],
)
async def test_formal_bad_response_is_bounded_and_does_not_retry_same_attempt(
    monkeypatch: pytest.MonkeyPatch, service: Service, mode: str
) -> None:
    service.mode = mode
    f, authority, _ = await document_call_fixture(
        monkeypatch,
        origin=service.origin,
        document=DocumentReadInput(
            document_key="document.v1", document_version=1, expected_checksum=SHA
        ),
    )
    gateway = TaskDocumentReadGateway(authority)
    with pytest.raises(ConnectorReadError):
        await gateway.execute(f.f.request)
    assert len(service.journal) == len(f.f.rows[DocumentToolDispatchRecord]) == 1
    with pytest.raises(DocumentToolDispatchPending):
        await gateway.execute(f.f.request)
    assert len(service.journal) == 1


@pytest.mark.parametrize("change", ["permission", "native", "target"])
async def test_credential_lookup_cannot_extend_authorization(
    monkeypatch: pytest.MonkeyPatch, service: Service, change: str
) -> None:
    f, authority, _ = await document_call_fixture(
        monkeypatch,
        origin=service.origin,
        credential_ref="env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
        document=DocumentReadInput(
            document_key="document.v1", document_version=1, expected_checksum=SHA
        ),
    )

    class Resolver:
        async def resolve(self, permit: ConnectorReadPermit) -> str:
            if change == "permission":
                f.f.f.original_grants = (f.f.f.original_policy,)
            elif change == "native":
                f.f.native_number = 2
            else:
                authority._targets = ConnectorTargetCatalog(())
            return "fixture-only"

    with pytest.raises((AuthorizationDenied, IdempotencyConflict, InvalidMutation)):
        await TaskDocumentReadGateway(authority, Resolver()).execute(f.f.request)
    assert not service.journal and len(f.f.rows[DocumentToolDispatchRecord]) == 1


async def test_formal_credential_is_sent_only_to_admitted_target_and_not_in_dispatch_fact(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, authority, _ = await document_call_fixture(
        monkeypatch,
        origin=service.origin,
        credential_ref="env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
        document=DocumentReadInput(
            document_key="document.v1", document_version=1, expected_checksum=SHA
        ),
    )

    class Resolver:
        async def resolve(self, permit: ConnectorReadPermit) -> str:
            assert permit.target.origin == service.origin
            return "fixture-only"

    await TaskDocumentReadGateway(authority, Resolver()).execute(f.f.request)
    assert service.credential_seen and len(service.journal) == 1
    assert "fixture-only" not in str(f.f.rows[DocumentToolDispatchRecord][0].body)


async def test_explicit_new_native_read_retry_counts_and_preserves_request_key(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, authority, _ = await document_call_fixture(
        monkeypatch,
        origin=service.origin,
        document=DocumentReadInput(
            document_key="document.v1", document_version=1, expected_checksum=SHA
        ),
    )
    service.mode = "http_failure"
    gateway = TaskDocumentReadGateway(authority)
    with pytest.raises(ConnectorReadError):
        await gateway.execute(f.f.request)
    f.f.native_number = 2
    service.mode = "valid"
    await gateway.execute(f.f.request)
    assert (
        len(service.journal)
        == len(f.f.rows[ToolCallAttempt])
        == len(f.f.rows[DocumentToolDispatchRecord])
        == 2
    )
    assert service.journal[0]["request_key"] == service.journal[1]["request_key"]


async def test_formal_registry_deadline_bounds_transport_and_keeps_unknown_dispatch(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, authority, _ = await document_call_fixture(
        monkeypatch,
        nested=True,
        origin=service.origin,
        timeout_seconds=1,
        document=DocumentReadInput(
            document_key="document.v1", document_version=1, expected_checksum=SHA
        ),
    )
    service.mode = "timeout"
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            TaskDocumentReadGateway(authority).execute(request_for(f, True)), timeout=3
        )
    assert time.monotonic() - started < 2.5
    assert len(service.journal) == len(f.f.rows[DocumentToolDispatchRecord]) == 1
