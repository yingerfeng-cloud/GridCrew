"""Real owned HTTP/SQLite snapshots; actual diagnostics with explicit registry/IAM stores.

Publication human/Artifact/Task grants remain the existing transport-only ports.
No provider, customer service, PostgreSQL or formal evaluation result is claimed.
"""

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest, DocumentReadInput
from gridcrew_contracts.document_publications import (
    DocumentPublicationPreview,
    publication_checksum,
)
from gridcrew_domain.assembly import AssetScope
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_journals import JournalStore
from gridcrew_testing.m3_publications import PublicationStore
from gridcrew_tool_gateway.document_connector import ReadOnlyDocumentGateway
from gridcrew_tool_gateway.service_journals import JournalReadError

from tests.fixtures.m3_publications import PublicationCase
from tests.fixtures.m3_service_journals import JournalCase
from tests.integration.test_m3_persistent_document_service import source_process

pytestmark = pytest.mark.integration
PREPARATION = Path("tests/fixtures/m3_parallel/synthetic_dataset.json")


async def test_actual_document_receipt_is_observed_without_another_business_request(
    tmp_path: Path,
) -> None:
    case = JournalCase()
    store = DocumentStore(tmp_path / "source", create=True)
    store.import_preparation(PREPARATION)
    journals = JournalStore(store, case.f.scope.to_payload())
    with running_server(store, "fixture-only", journals=journals) as server:
        await case.bind(f"http://127.0.0.1:{server.server_port}")
        with store.connect() as c:
            checksum = c.execute(
                "SELECT checksum FROM documents WHERE document_key='source.alpha' AND version=1"
            ).fetchone()[0]
        output = await ReadOnlyDocumentGateway(case.authority, case.credentials).read_document(
            case.subject,
            ConnectorDiagnosticReadRequest(
                operation_key="actual.document.read",
                connector=case.request.connector,
                environment=case.request.environment,
                input=DocumentReadInput(
                    document_key="source.alpha", document_version=1, expected_checksum=checksum
                ),
            ),
        )
        snapshot = await case.gateway.read_window(case.subject, case.request)
        entry = snapshot.pages[0].page.document_entries[0]
        assert entry.receipt_id == output.receipt_id and entry.receipt_sha256 is not None
        assert len(store.attempts()) == 1 and snapshot.pages[-1].page.complete
        assert b"content_base64" not in snapshot.pages[0].raw_response
        assert b"fixture-only" not in snapshot.pages[0].raw_response


@pytest.mark.parametrize("scope_level", ["workspace", "organization"])
async def test_actual_publication_prefix_matches_lookup_write_bytes_and_original_instance(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    scope_level: str,
) -> None:
    publication = await PublicationCase.create(monkeypatch, "http://127.0.0.1:18329")
    s = publication.intent.scope
    case = JournalCase(AssetScope(s.tenant_id, s.organization_id, s.workspace_id))
    from gridcrew_application import ScopeType

    declared_scope = AssetScope(
        s.tenant_id, s.organization_id, s.workspace_id if scope_level == "workspace" else None
    )
    case.allow(ScopeType.WORKSPACE if scope_level == "workspace" else ScopeType.ORGANIZATION)
    store = DocumentStore(tmp_path / "source", create=True)
    pubs = PublicationStore(store)
    journals = JournalStore(store, declared_scope.to_payload())
    with running_server(store, "fixture-only", publications=pubs, journals=journals) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        # Bind the transport fixture before its first preview; no actual platform
        # approval or previous execution is relabelled by this explicit port.
        target = replace(publication.authority.permit.target, origin=origin)
        publication.intent = publication.intent.model_copy(
            update={"target_checksum": target.checksum}
        )
        publication.authority.permit = replace(
            publication.authority.permit, target=target, intent_checksum=publication.intent.checksum
        )
        await case.bind(origin, limit=1, target_scope=declared_scope)
        opening = await case.gateway.read_page(case.subject, case.request)
        assert opening.page.complete and opening.page.publication_end_sequence == 0
        preview = await publication.gateway.preview(publication.subject, publication.intent)
        assert isinstance(preview.value, DocumentPublicationPreview)
        publication.grant(preview.value)
        result = await publication.gateway.publish(publication.subject, publication.intent)
        request = case.request.model_copy(
            update={
                "input": case.request.input.model_copy(
                    update={"expected_instance_id": opening.page.instance_id}
                )
            }
        )
        observed = await case.gateway.read_window(case.subject, request)
        entries = [e for p in observed.pages for e in p.page.publication_entries]
        assert [e.phase for e in entries] == ["preview", "lookup", "write"]
        assert [e.status for e in entries] == [200, 404, 200]
        assert all(e.task_id == publication.intent.task_id for e in entries)
        assert entries[-1].receipt_sha256 == publication_checksum(result.value)
        assert entries[-1].content_sha256 == publication.intent.parameters.source.checksum
        assert len(observed.pages) == 3 and observed.pages[-1].page.complete
        with store.connect() as c:
            assert c.execute("SELECT count(*) FROM publication_journal").fetchone()[0] == 3
            assert c.execute("SELECT count(*) FROM publications").fetchone()[0] == 1


async def test_snapshot_endpoint_is_disabled_for_existing_service_defaults(tmp_path: Path) -> None:
    case = JournalCase()
    store = DocumentStore(tmp_path / "source", create=True)
    with running_server(store, "fixture-only") as server:
        await case.bind(f"http://127.0.0.1:{server.server_port}")
        with pytest.raises(JournalReadError, match="journal_http_failure"):
            await case.gateway.read_page(case.subject, case.request)
        assert not store.attempts()


async def test_wrong_service_scope_never_exports_its_snapshot(tmp_path: Path) -> None:
    case = JournalCase()
    store = DocumentStore(tmp_path / "source", create=True)
    wrong = {**case.f.scope.to_payload(), "tenant_id": str(uuid4())}
    journals = JournalStore(store, wrong)
    with running_server(store, "fixture-only", journals=journals) as server:
        await case.bind(f"http://127.0.0.1:{server.server_port}")
        with pytest.raises(JournalReadError, match="journal_snapshot_source_mismatch"):
            await case.gateway.read_page(case.subject, case.request)


async def test_real_process_reopen_preserves_instance_and_original_receipt(tmp_path: Path) -> None:
    import json

    case = JournalCase()
    store = DocumentStore(tmp_path / "source", create=True)
    store.import_preparation(PREPARATION)
    scope = tmp_path / "journal-scope.json"
    scope.write_text(json.dumps(case.f.scope.to_payload()))
    with store.connect() as c:
        checksum = c.execute(
            "SELECT checksum FROM documents WHERE document_key='source.alpha' AND version=1"
        ).fetchone()[0]
    with source_process(store.path.parent, journal_scope=scope) as (origin, first_process):
        await case.bind(origin)
        opening = await case.gateway.read_page(case.subject, case.request)
        output = await ReadOnlyDocumentGateway(case.authority, case.credentials).read_document(
            case.subject,
            ConnectorDiagnosticReadRequest(
                operation_key="before.restart",
                connector=case.request.connector,
                environment=case.request.environment,
                input=DocumentReadInput(
                    document_key="source.alpha", document_version=1, expected_checksum=checksum
                ),
            ),
        )
    assert first_process.returncode == 0
    with source_process(store.path.parent, journal_scope=scope) as (origin, second_process):
        current = await JournalCase(case.f.scope).bind(origin)
        request = current.request.model_copy(
            update={
                "input": current.request.input.model_copy(
                    update={"expected_instance_id": opening.page.instance_id}
                )
            }
        )
        result = await current.gateway.read_window(current.subject, request)
        assert result.pages[0].page.instance_id == opening.page.instance_id
        assert result.pages[0].page.document_entries[0].receipt_id == output.receipt_id
        assert result.pages[-1].page.complete
    assert second_process.returncode == 0 and len(store.attempts()) == 1
