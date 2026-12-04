"""Actual owned SQLite prefix snapshots and current diagnostic source authorization."""

import json
import sqlite3
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationSnapshot
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.service_journals import JournalPageInput, ServiceJournalPage
from gridcrew_testing.m3_documents import DocumentStore
from gridcrew_testing.m3_journals import JournalStore

from tests.fixtures.m3_service_journals import JournalCase

PREPARATION = Path("tests/fixtures/m3_parallel/synthetic_dataset.json")


def source(tmp_path: Path) -> tuple[DocumentStore, JournalStore, dict[str, str]]:
    store = DocumentStore(tmp_path / "owned-source", create=True)
    store.import_preparation(PREPARATION)
    scope = {
        "tenant_id": str(uuid4()),
        "organization_id": str(uuid4()),
        "workspace_id": str(uuid4()),
    }
    return store, JournalStore(store, scope), scope


def page(store: JournalStore, request: JournalPageInput) -> ServiceJournalPage:
    return ServiceJournalPage.model_validate(
        store.snapshot(assembly_bytes(request.model_dump(mode="json")))
    )


def test_real_receipts_and_empty_prefix_survive_private_instance_reopen(tmp_path: Path) -> None:
    store, journals, scope = source(tmp_path)
    first = page(journals, JournalPageInput(request_key="first"))
    assert first.complete and not first.document_entries and first.document_end_sequence == 0
    _, read = store.read("actual.read", "source.alpha", 1)
    second = page(
        JournalStore(DocumentStore(store.path.parent), scope),
        JournalPageInput(request_key="second", expected_instance_id=first.instance_id),
    )
    assert second.instance_id == first.instance_id and second.document_end_sequence == 1
    assert str(second.document_entries[0].receipt_id) == read["receipt_id"]
    assert second.document_entries[0].receipt_sha256 is not None
    assert len(store.attempts()) == 1


def test_followup_pages_preserve_the_original_upper_fence(tmp_path: Path) -> None:
    store, journals, _ = source(tmp_path)
    for i in range(3):
        store.read(f"read.{i}", "source.alpha", 1)
    first = page(journals, JournalPageInput(request_key="first", limit=1))
    assert first.document_end_sequence == 3 and not first.complete
    store.read("late.read", "source.alpha", 2)
    second = page(
        journals,
        JournalPageInput(
            request_key="second",
            limit=1,
            after_document_sequence=1,
            through_document_sequence=3,
            through_publication_sequence=0,
            expected_instance_id=first.instance_id,
        ),
    )
    last = page(
        journals,
        second.request.model_copy(update={"request_key": "last", "after_document_sequence": 2}),
    )
    assert last.complete and last.next_document_sequence == 3 and len(store.attempts()) == 4
    assert second.document_entries[0].sequence == 2 and last.document_entries[0].sequence == 3


@pytest.mark.parametrize(
    "change", ["scope", "instance", "cursor", "removed_guard", "gap", "public_identity", "symlink"]
)
def test_wrong_instance_or_damaged_source_is_not_an_empty_success(
    tmp_path: Path, change: str
) -> None:
    store, journals, scope = source(tmp_path)
    store.read("original", "source.alpha", 1)
    request = JournalPageInput(request_key="test")
    if change == "scope":
        with pytest.raises(ValueError):
            JournalStore(store, {**scope, "tenant_id": str(uuid4())})
        return
    if change == "instance":
        request = request.model_copy(update={"expected_instance_id": uuid4()})
    elif change == "cursor":
        request = request.model_copy(update={"after_document_sequence": 2})
    elif change == "removed_guard":
        with store.connect() as c:
            c.execute("DROP TRIGGER journal_no_update")
    elif change == "gap":
        store.read("other", "source.alpha", 1)
        with store.connect() as c:
            c.execute("DROP TRIGGER journal_no_delete")
            c.execute("DELETE FROM journal WHERE sequence=1")
            c.execute(
                "CREATE TRIGGER journal_no_delete BEFORE DELETE ON journal "
                "BEGIN SELECT RAISE(ABORT,'no'); END"
            )
    elif change == "public_identity":
        journals._path.chmod(0o644)
    else:
        original = journals._path.with_suffix(".original")
        journals._path.rename(original)
        journals._path.symlink_to(original)
    with pytest.raises((ValueError, sqlite3.Error, OSError)):
        page(journals, request)


@pytest.mark.parametrize(
    "field,value",
    [
        ("limit", True),
        ("limit", 129),
        ("after_document_sequence", -1),
        ("after_document_sequence", True),
        ("through_publication_sequence", -1),
    ],
)
def test_service_rejects_untyped_or_unbounded_cursors(
    tmp_path: Path, field: str, value: object
) -> None:
    _, journals, _ = source(tmp_path)
    request = JournalPageInput(request_key="invalid").model_dump(mode="json")
    request[field] = value
    with pytest.raises(ValueError):
        journals.snapshot(assembly_bytes(request))


def test_oversized_and_recursively_nested_requests_are_finite_failures(tmp_path: Path) -> None:
    _, journals, _ = source(tmp_path)
    for raw in (b" " * 4097, b'{"payload":' + b"[" * 1500 + b"0" + b"]" * 1500 + b"}"):
        with pytest.raises(ValueError):
            journals.snapshot(raw)


async def test_actual_authority_requires_connector_test_without_writing_metadata() -> None:
    case = await JournalCase().bind("http://127.0.0.1:18329")
    before = case.f.rows.writes
    permit = await case.authority.require_journal_snapshot(case.subject, case.request)
    assert permit.target.scope == case.f.scope and case.f.rows.writes == before
    case.f.snapshot = AuthorizationSnapshot(case.f.actor, ())
    with pytest.raises(AuthorizationDenied):
        await case.authority.require_journal_snapshot(case.subject, case.request)
    assert case.f.rows.writes == before


def test_old_API_import_is_the_same_shared_authority_class() -> None:
    from gridcrew_api.registry_diagnostic_authority import RegistryDiagnosticAuthority as old
    from gridcrew_tool_gateway.registry_diagnostic_authority import (
        RegistryDiagnosticAuthority as current,
    )

    assert old is current


async def test_workspace_grant_cannot_read_a_tenant_wide_source_journal() -> None:
    from gridcrew_application import ScopeType
    from gridcrew_domain.assembly import AssetScope

    case = JournalCase()
    case.allow(ScopeType.TENANT)
    await case.bind("http://127.0.0.1:18329", target_scope=AssetScope(case.f.scope.tenant_id))
    case.allow(ScopeType.WORKSPACE)
    with pytest.raises(AuthorizationDenied, match="Whole-source"):
        await case.authority.require_journal_snapshot(case.subject, case.request)


async def mocked_gateway(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    limit: int = 128,
    count: int = 1,
    change: Callable[[JournalCase, DocumentStore, dict[str, Any], int], tuple[int, dict[str, str]]]
    | None = None,
) -> tuple[JournalCase, DocumentStore, list[httpx.Request]]:
    import base64

    import httpx

    case = await JournalCase().bind("http://127.0.0.1:18329", limit=limit)
    store = DocumentStore(tmp_path / "source", create=True)
    store.import_preparation(PREPARATION)
    journals = JournalStore(store, case.f.scope.to_payload())
    for i in range(count):
        store.read(f"read.{i}", "source.alpha", 1)
    calls: list[httpx.Request] = []

    class Bytes(httpx.AsyncByteStream):
        def __init__(self, value: bytes) -> None:
            self.value = value

        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield self.value

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.url.path == "/v1/acceptance/journal-snapshot"
        body = journals.snapshot(
            base64.b64decode(request.headers["X-GridCrew-Journal-Request"], validate=True)
        )
        status = 200
        extra: dict[str, str] = {}
        if change is not None:
            status, extra = change(case, store, body, len(calls))
        raw = json.dumps(body, ensure_ascii=False).encode()
        return httpx.Response(
            status,
            headers={
                "Content-Type": "application/json",
                "Content-Encoding": "identity",
                "Content-Length": str(len(raw)),
                **extra,
            },
            stream=Bytes(raw),
        )

    original = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs)
    )
    return case, store, calls


async def test_gateway_fixes_fences_and_ignores_later_appends(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def late(case, store, body, number):  # type: ignore[no-untyped-def]
        if number == 1:
            store.read("after.fence", "source.alpha", 2)
        return 200, {}

    case, store, calls = await mocked_gateway(monkeypatch, tmp_path, count=3, limit=1, change=late)
    result = await case.gateway.read_window(case.subject, case.request)
    assert len(result.pages) == len(calls) == 3
    assert [e.sequence for p in result.pages for e in p.page.document_entries] == [1, 2, 3]
    assert len(store.attempts()) == 4 and result.pages[-1].page.complete


@pytest.mark.parametrize(
    "mode",
    [
        "wrong_scope",
        "changed_instance",
        "gap",
        "hidden_partial",
        "wrong_request",
        "redirect",
        "status",
        "encoding",
        "content_type",
        "length",
        "timeout",
        "cancel",
    ],
)
async def test_bad_source_never_returns_a_partial_or_retried_journal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mode: str,
) -> None:
    import asyncio

    import httpx
    from gridcrew_tool_gateway.service_journals import JournalReadError

    def mutate(case, store, body, number):  # type: ignore[no-untyped-def]
        headers = {}
        status = 200
        if mode == "wrong_scope":
            body["scope"]["tenant_id"] = str(uuid4())
        elif mode == "changed_instance":
            body["instance_id"] = str(uuid4())
            body["request"]["expected_instance_id"] = str(uuid4())
        elif mode == "gap":
            body["document_entries"][0]["sequence"] = 2
        elif mode == "hidden_partial":
            body["document_entries"] = []
        elif mode == "wrong_request":
            body["request"]["request_key"] = "other"
        elif mode == "redirect":
            status = 302
            headers = {"Location": "http://127.0.0.1:19999/unsafe"}
        elif mode == "status":
            status = 500
        elif mode == "encoding":
            headers = {"Content-Encoding": "gzip"}
        elif mode == "content_type":
            headers = {"Content-Type": "text/plain"}
        elif mode == "length":
            headers = {"Content-Length": "1048577"}
        elif mode == "timeout":
            raise httpx.ReadTimeout("private source diagnostic")
        else:
            raise asyncio.CancelledError
        return status, headers

    case, _, calls = await mocked_gateway(monkeypatch, tmp_path, change=mutate)
    with pytest.raises(asyncio.CancelledError if mode == "cancel" else JournalReadError) as caught:
        await case.gateway.read_page(case.subject, case.request)
    assert len(calls) == 1
    assert "private source" not in str(caught.value)


async def test_current_permission_denial_precedes_http_and_credential_resolution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    case, _, calls = await mocked_gateway(monkeypatch, tmp_path)
    case.f.snapshot = AuthorizationSnapshot(case.f.actor, ())
    with pytest.raises(AuthorizationDenied):
        await case.gateway.read_page(case.subject, case.request)
    assert not calls and case.credentials.calls == 0


async def test_revocation_during_http_discards_the_actual_response(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def revoke(case, store, body, number):  # type: ignore[no-untyped-def]
        case.f.snapshot = AuthorizationSnapshot(case.f.actor, ())
        return 200, {}

    case, _, calls = await mocked_gateway(monkeypatch, tmp_path, change=revoke)
    with pytest.raises(AuthorizationDenied):
        await case.gateway.read_page(case.subject, case.request)
    assert len(calls) == 1


async def test_bounded_paging_cannot_return_32_partial_pages_as_a_complete_window(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from gridcrew_tool_gateway.service_journals import JournalReadError

    case, store, calls = await mocked_gateway(monkeypatch, tmp_path, count=33, limit=1)
    with pytest.raises(JournalReadError, match="journal_window_page_bound"):
        await case.gateway.read_window(case.subject, case.request)
    assert len(calls) == 32 and len(store.attempts()) == 33


async def test_credential_io_revocation_is_rechecked_before_any_http(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from gridcrew_tool_gateway.document_connector import ConnectorReadPermit

    case, _, calls = await mocked_gateway(monkeypatch, tmp_path)

    async def revoke(permit: ConnectorReadPermit) -> str:
        case.f.snapshot = AuthorizationSnapshot(case.f.actor, ())
        return "fixture-only"

    monkeypatch.setattr(case.credentials, "resolve", revoke)
    with pytest.raises(AuthorizationDenied):
        await case.gateway.read_page(case.subject, case.request)
    assert not calls


async def test_an_ordinary_document_diagnostic_permit_cannot_be_reused_for_the_journal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from typing import cast

    from gridcrew_application import AuthorizationSubject
    from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest
    from gridcrew_contracts.service_journals import JournalDiagnosticRequest
    from gridcrew_tool_gateway.document_connector import ConnectorReadPermit
    from gridcrew_tool_gateway.service_journals import JournalReadError, ReadOnlyJournalGateway

    case, _, calls = await mocked_gateway(monkeypatch, tmp_path)
    # Deliberate server-port miscomposition: the older document path accepts its
    # typed argument and never proves the journal's whole-target data permission.
    old_permit = await case.authority.require_diagnostic_read(
        case.subject, cast(ConnectorDiagnosticReadRequest, case.request)
    )

    class OldPermitPort:
        async def require_journal_snapshot(
            self, subject: AuthorizationSubject, request: JournalDiagnosticRequest
        ) -> ConnectorReadPermit:
            return old_permit

    with pytest.raises(JournalReadError, match="authorization_witness"):
        await ReadOnlyJournalGateway(OldPermitPort(), case.credentials).read_page(
            case.subject, case.request
        )
    assert not calls and case.credentials.calls == 0


@pytest.mark.parametrize("field", ["tenant_id", "organization_id"])
async def test_service_never_exports_publication_facts_outside_its_declared_scope(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    field: str,
) -> None:
    import base64

    from gridcrew_testing.m3_publications import PublicationStore

    from tests.fixtures.m3_publications import PublicationCase

    case = await PublicationCase.create(monkeypatch, "http://127.0.0.1:18329")
    store = DocumentStore(tmp_path / "source", create=True)
    publications = PublicationStore(store)
    assert (
        publications.preview(
            case.intent.parameters.publication_key,
            base64.b64encode(assembly_bytes(case.intent.model_dump(mode="json"))).decode(),
        )[0]
        == 200
    )
    declared = case.intent.scope.model_dump(mode="json")
    declared[field] = str(uuid4())
    declared["workspace_id"] = None
    journals = JournalStore(store, declared)
    with pytest.raises(sqlite3.IntegrityError, match="another journal scope"):
        page(journals, JournalPageInput(request_key="foreign.publication"))
