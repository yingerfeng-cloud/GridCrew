"""Actual owned HTTP/SQLite admission fence; Registry/IAM/approval remain explicit ports."""

import asyncio
import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationSnapshot
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest, DocumentReadInput
from gridcrew_contracts.service_fences import ServiceFenceInput, ServiceFenceRequest
from gridcrew_domain.assembly import AssetScope
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_fences import AdmissionFenceStore
from gridcrew_testing.m3_journals import JournalStore
from gridcrew_testing.m3_publications import PublicationStore
from gridcrew_tool_gateway.document_connector import ConnectorReadError, ReadOnlyDocumentGateway
from gridcrew_tool_gateway.service_fences import ExclusiveSourceFenceGateway, ServiceFenceError

from tests.fixtures.m3_publications import PublicationCase
from tests.fixtures.m3_service_journals import JournalCase
from tests.integration.test_m3_persistent_document_service import source_process

pytestmark = pytest.mark.integration


def request(case: JournalCase, owner: str, instance: str) -> ServiceFenceRequest:
    return ServiceFenceRequest(
        connector=case.request.connector,
        environment=case.request.environment,
        input=ServiceFenceInput(
            request_key="actual.owned.seal",
            exclusive_owner=UUID(owner),
            expected_instance_id=UUID(instance),
            expected_scope=AssetScopeContract.model_validate(case.f.scope.to_payload()),
        ),
    )


async def test_actual_gateway_seals_source_but_retains_late_http_attempts(tmp_path: Path) -> None:
    case = JournalCase()
    documents = DocumentStore(tmp_path / "owned", create=True)
    documents.import_preparation(Path("tests/fixtures/m3_parallel/synthetic_dataset.json"))
    owner = str(uuid4())
    journals = JournalStore(documents, case.f.scope.to_payload(), exclusive_owner=owner)
    fences = AdmissionFenceStore(journals, owner)
    with running_server(documents, "fixture-only", journals=journals, fences=fences) as server:
        await case.bind(f"http://127.0.0.1:{server.server_port}")
        gateway = ExclusiveSourceFenceGateway(case.authority, case.credentials)
        sealed = await gateway.seal(case.subject, request(case, owner, journals._identity))
        with documents.connect() as c:
            checksum = c.execute(
                "SELECT checksum FROM documents WHERE document_key='source.alpha' AND version=1"
            ).fetchone()[0]
        with pytest.raises(ConnectorReadError):
            await ReadOnlyDocumentGateway(case.authority, case.credentials).read_document(
                case.subject,
                ConnectorDiagnosticReadRequest(
                    operation_key="late.actual.document",
                    connector=case.request.connector,
                    environment=case.request.environment,
                    input=DocumentReadInput(
                        document_key="source.alpha", document_version=1, expected_checksum=checksum
                    ),
                ),
            )
        snapshot = await case.gateway.read_window(case.subject, case.request)
        assert [e.status for p in snapshot.pages for e in p.page.document_entries] == [423]
        assert sealed.value.document_end_sequence == 0 and sealed.value.business_rows[1] == 0
        assert (
            await gateway.seal(case.subject, request(case, owner, journals._identity))
        ).value == sealed.value
        assert b"fixture-only" not in sealed.raw_response


async def test_actual_default_source_cannot_be_closed_without_explicit_exclusive_owner(
    tmp_path: Path,
) -> None:
    case = JournalCase()
    documents = DocumentStore(tmp_path / "shared", create=True)
    journals = JournalStore(documents, case.f.scope.to_payload())
    with running_server(documents, "fixture-only", journals=journals) as server:
        await case.bind(f"http://127.0.0.1:{server.server_port}")
        with pytest.raises(ServiceFenceError, match="not_established"):
            await ExclusiveSourceFenceGateway(case.authority, case.credentials).seal(
                case.subject, request(case, str(uuid4()), journals._identity)
            )
        assert not documents.attempts()


async def test_actual_process_restart_cannot_reopen_a_sealed_source(tmp_path: Path) -> None:
    case = JournalCase()
    documents = DocumentStore(tmp_path / "process", create=True)
    scope = tmp_path / "scope.json"
    scope.write_text(json.dumps(case.f.scope.to_payload()))
    owner = str(uuid4())
    with source_process(documents.path.parent, journal_scope=scope, exclusive_owner=owner) as (
        origin,
        _,
    ):
        await case.bind(origin)
        journals = JournalStore(documents, case.f.scope.to_payload())
        sealed = await ExclusiveSourceFenceGateway(case.authority, case.credentials).seal(
            case.subject, request(case, owner, journals._identity)
        )
    # Even omitting the control flag cannot reopen the persisted business gate.
    with source_process(documents.path.parent, journal_scope=scope) as (origin, _):
        current = await JournalCase(case.f.scope).bind(origin)
        with pytest.raises(ConnectorReadError):
            await ReadOnlyDocumentGateway(current.authority, current.credentials).read_document(
                current.subject,
                ConnectorDiagnosticReadRequest(
                    operation_key="after.process.restart",
                    connector=current.request.connector,
                    environment=current.request.environment,
                    input=DocumentReadInput(
                        document_key="missing", document_version=1, expected_checksum="a" * 64
                    ),
                ),
            )
        entries = await current.gateway.read_window(current.subject, current.request)
        assert entries.pages[0].page.document_entries[0].status == 423
        assert entries.pages[0].page.instance_id == sealed.value.instance_id


async def test_actual_publication_receipt_and_content_cannot_appear_after_seal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    publication = await PublicationCase.create(monkeypatch, "http://127.0.0.1:18329")
    s = publication.intent.scope
    case = JournalCase(AssetScope(s.tenant_id, s.organization_id, s.workspace_id))
    documents = DocumentStore(tmp_path / "publication", create=True)
    pubs = PublicationStore(documents)
    owner = str(uuid4())
    journals = JournalStore(documents, case.f.scope.to_payload(), exclusive_owner=owner)
    fences = AdmissionFenceStore(journals, owner)
    from dataclasses import replace

    from gridcrew_contracts.document_publications import DocumentPublicationPreview
    from gridcrew_tool_gateway.document_publications import PublicationRejected

    with running_server(
        documents, "fixture-only", publications=pubs, journals=journals, fences=fences
    ) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        target = replace(publication.authority.permit.target, origin=origin)
        publication.intent = publication.intent.model_copy(
            update={"target_checksum": target.checksum}
        )
        publication.authority.permit = replace(
            publication.authority.permit, target=target, intent_checksum=publication.intent.checksum
        )
        await case.bind(origin)
        preview = await publication.gateway.preview(publication.subject, publication.intent)
        assert isinstance(preview.value, DocumentPublicationPreview)
        publication.grant(preview.value)
        seal = await ExclusiveSourceFenceGateway(case.authority, case.credentials).seal(
            case.subject, request(case, owner, journals._identity)
        )
        with pytest.raises(PublicationRejected):
            await publication.gateway.publish(publication.subject, publication.intent)
        with documents.connect() as c:
            assert c.execute("SELECT count(*) FROM publications").fetchone()[0] == 0
            assert c.execute("SELECT count(*) FROM publication_receipts").fetchone()[0] == 0
        assert seal.value.publication_end_sequence == 1
        entries = await case.gateway.read_window(case.subject, case.request)
        assert [e.status for p in entries.pages for e in p.page.publication_entries] == [200, 423]


async def test_http_request_waiting_before_admission_cannot_cross_the_seal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    case = JournalCase()
    documents = DocumentStore(tmp_path / "late", create=True)
    documents.import_preparation(Path("tests/fixtures/m3_parallel/synthetic_dataset.json"))
    owner = str(uuid4())
    journals = JournalStore(documents, case.f.scope.to_payload(), exclusive_owner=owner)
    fences = AdmissionFenceStore(journals, owner)
    entered, release = threading.Event(), threading.Event()
    original = documents.read

    def delayed(*args):  # type: ignore[no-untyped-def]
        entered.set()
        assert release.wait(5)
        return original(*args)

    monkeypatch.setattr(documents, "read", delayed)
    with running_server(documents, "fixture-only", journals=journals, fences=fences) as server:
        await case.bind(f"http://127.0.0.1:{server.server_port}")
        with documents.connect() as c:
            checksum = c.execute(
                "SELECT checksum FROM documents WHERE document_key='source.alpha' AND version=1"
            ).fetchone()[0]
        task = asyncio.create_task(
            ReadOnlyDocumentGateway(case.authority, case.credentials).read_document(
                case.subject,
                ConnectorDiagnosticReadRequest(
                    operation_key="already.arrived",
                    connector=case.request.connector,
                    environment=case.request.environment,
                    input=DocumentReadInput(
                        document_key="source.alpha", document_version=1, expected_checksum=checksum
                    ),
                ),
            )
        )
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            seal = await ExclusiveSourceFenceGateway(case.authority, case.credentials).seal(
                case.subject, request(case, owner, journals._identity)
            )
        finally:
            release.set()
        with pytest.raises(ConnectorReadError):
            await task
        with documents.connect() as c:
            assert c.execute("SELECT count(*) FROM receipts").fetchone()[0] == 0
        assert seal.value.document_end_sequence == 0 and documents.attempts()[0]["status"] == 423


@pytest.mark.parametrize("mode", ["scope", "permission"])
async def test_wrong_scope_or_current_denial_happens_before_secret_resolution_and_send(
    tmp_path: Path, mode: str
) -> None:
    case = JournalCase()
    documents = DocumentStore(tmp_path / "owner", create=True)
    owner = str(uuid4())
    journals = JournalStore(documents, case.f.scope.to_payload(), exclusive_owner=owner)
    fences = AdmissionFenceStore(journals, owner)
    with running_server(documents, "fixture-only", journals=journals, fences=fences) as server:
        await case.bind(f"http://127.0.0.1:{server.server_port}")
        frame = request(case, owner, journals._identity)
        error: type[Exception] = ServiceFenceError
        if mode == "scope":
            scope = frame.input.expected_scope.model_copy(update={"tenant_id": uuid4()})
            frame = frame.model_copy(
                update={"input": frame.input.model_copy(update={"expected_scope": scope})}
            )
        else:
            case.f.snapshot = AuthorizationSnapshot(case.f.actor, ())
            error = AuthorizationDenied
        before = case.credentials.calls
        with pytest.raises(error):
            await ExclusiveSourceFenceGateway(case.authority, case.credentials).seal(
                case.subject, frame
            )
        assert case.credentials.calls == before
        from gridcrew_testing.m3_fences import admission_fenced

        with documents.connect() as c:
            assert not admission_fenced(c)
