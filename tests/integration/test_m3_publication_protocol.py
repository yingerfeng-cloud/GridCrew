"""Real owned HTTP/SQLite/process recovery; publication authority/Artifact are doubles.

These are not actual GridCrew Task/approval grants, PostgreSQL or provider tests.
"""

import asyncio
import socket
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied
from gridcrew_contracts.document_publications import (
    DocumentPublicationPreview,
    DocumentPublicationReceipt,
)
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_publications import PublicationStore
from gridcrew_tool_gateway import document_publications
from gridcrew_tool_gateway.document_publications import (
    PublicationOutcomeUnknown,
    PublicationRejected,
)

from tests.fixtures.m3_publications import PublicationCase
from tests.integration.test_m3_persistent_document_service import source_process

pytestmark = pytest.mark.integration


@dataclass
class OwnedService:
    store: DocumentStore
    server: ThreadingHTTPServer

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def counts(self) -> tuple[int, int]:
        with self.store.connect() as connection:
            return (
                connection.execute("SELECT count(*) FROM publications").fetchone()[0],
                connection.execute("SELECT count(*) FROM publication_receipts").fetchone()[0],
            )

    def journal(self) -> list[dict[str, Any]]:
        with self.store.connect() as connection:
            return [
                dict(r)
                for r in connection.execute("SELECT * FROM publication_journal ORDER BY sequence")
            ]


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[OwnedService]:
    store = DocumentStore(tmp_path / "owned-publication-service", create=True)
    with running_server(store, "fixture-only", publications=PublicationStore(store)) as server:
        yield OwnedService(store, server)


async def prepared(monkeypatch: pytest.MonkeyPatch, owned: OwnedService) -> PublicationCase:
    case = await PublicationCase.create(monkeypatch, owned.origin)
    observed = await case.gateway.preview(case.subject, case.intent)
    assert isinstance(observed.value, DocumentPublicationPreview)
    case.grant(observed.value)
    return case


async def test_real_preview_zero_writes_then_exact_pinned_bytes_and_idempotent_receipt(
    monkeypatch: pytest.MonkeyPatch, owned: OwnedService
) -> None:
    case = await PublicationCase.create(monkeypatch, owned.origin)
    observed = await case.gateway.preview(case.subject, case.intent)
    assert isinstance(observed.value, DocumentPublicationPreview)
    assert observed.value.effect == "read" and owned.counts() == (0, 0)
    with pytest.raises(PublicationRejected, match="actual_approval_required"):
        await case.gateway.publish(case.subject, case.intent)
    assert len(owned.journal()) == 1
    case.grant(observed.value)
    actual = await case.gateway.publish(case.subject, case.intent)
    assert isinstance(actual.value, DocumentPublicationReceipt)
    assert actual.value.checksum == case.intent.parameters.source.checksum
    assert (await case.gateway.publish(case.subject, case.intent)).value == actual.value
    lookup = await case.gateway.lookup(case.subject, case.intent)
    assert lookup is not None and lookup.value == actual.value
    assert owned.counts() == (1, 1)
    assert [r["phase"] for r in owned.journal()] == [
        "preview",
        "lookup",
        "write",
        "lookup",
        "lookup",
    ]
    with owned.store.connect() as connection:
        assert (
            connection.execute("SELECT content FROM publications").fetchone()[0]
            == case.fixture.d.m.sources[0].content
        )


@pytest.mark.parametrize("at", ["artifact", "credential"])
async def test_current_authority_revoked_during_io_sends_nothing(
    monkeypatch: pytest.MonkeyPatch, owned: OwnedService, at: str
) -> None:
    case = await PublicationCase.create(monkeypatch, owned.origin)
    if at == "credential":
        case.credentials.revoke = True
    else:

        async def revoked(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
            case.authority.denied = True
            return case.fixture.d.m.sources[0]

        case.artifacts.download_bounded.side_effect = revoked
    with pytest.raises(AuthorizationDenied):
        await case.gateway.preview(case.subject, case.intent)
    assert not owned.journal() and owned.counts() == (0, 0)


@pytest.mark.parametrize(
    "field",
    ["parameters", "target_checksum", "environment", "tool", "input_digest", "input_revision"],
)
async def test_changed_intent_cannot_reuse_original_authority(
    monkeypatch: pytest.MonkeyPatch, owned: OwnedService, field: str
) -> None:
    case = await PublicationCase.create(monkeypatch, owned.origin)
    value: Any = "0" * 64
    if field == "parameters":
        value = case.intent.parameters.model_copy(update={"publication_key": "another.result"})
    elif field in ("environment", "tool"):
        value = getattr(case.intent, field).model_copy(update={"object_id": uuid4()})
    elif field == "input_revision":
        value = 2
    with pytest.raises(PublicationRejected, match="authority_witness"):
        await case.gateway.preview(case.subject, case.intent.model_copy(update={field: value}))
    assert not owned.journal() and owned.counts() == (0, 0)


@pytest.mark.parametrize(
    "mode", ["missing", "subject", "parameters", "preview", "condition", "source_condition"]
)
async def test_copied_or_changed_approval_facts_never_reach_write(
    monkeypatch: pytest.MonkeyPatch, owned: OwnedService, mode: str
) -> None:
    case = await prepared(monkeypatch, owned)
    permit = case.authority.permit
    document, execution, original_preview = (
        permit.approval_document,
        permit.approval_execution,
        permit.preview,
    )
    assert document and execution and original_preview
    if mode == "missing":
        permit = replace(permit, approval_execution=None)
    elif mode == "subject":
        permit = replace(
            permit,
            approval_execution=execution.model_copy(update={"subject_digest": "0" * 64}),
        )
    elif mode == "parameters":
        changed = document.parameters[0].model_copy(update={"parameters_json": "{}"})
        permit = replace(
            permit,
            approval_document=document.model_copy(update={"parameters": (changed,)}),
        )
    elif mode == "preview":
        permit = replace(
            permit, preview=original_preview.model_copy(update={"receipt_id": uuid4()})
        )
    elif mode == "condition":
        permit = replace(
            permit,
            approval_execution=execution.model_copy(update={"max_output_bytes": 32}),
        )
    else:
        permit = replace(
            permit,
            approval_execution=execution.model_copy(update={"require_source_checksum": "0" * 64}),
        )
    case.authority.permit = permit
    with pytest.raises(PublicationRejected):
        await case.gateway.publish(case.subject, case.intent)
    assert [r["phase"] for r in owned.journal()] == ["preview"] and owned.counts() == (0, 0)


async def test_real_wire_response_lost_after_commit_is_queried_without_second_put(
    monkeypatch: pytest.MonkeyPatch, owned: OwnedService
) -> None:
    case = await prepared(monkeypatch, owned)
    original: Any = owned.server.RequestHandlerClass
    state = {"dropped": False}

    def drop_reply(self: Any, status: int, body: dict[str, Any]) -> None:
        if self.command == "PUT" and body.get("effect") == "write" and not state["dropped"]:
            state["dropped"] = True
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        original.reply(self, status, body)

    owned.server.RequestHandlerClass = type("OwnedDropReply", (original,), {"reply": drop_reply})
    with pytest.raises(PublicationOutcomeUnknown, match="transport_unresolved"):
        await case.gateway.publish(case.subject, case.intent)
    assert state["dropped"] and owned.counts() == (1, 1)
    recovered = await case.gateway.publish(case.subject, case.intent)
    assert isinstance(recovered.value, DocumentPublicationReceipt)
    assert [r["phase"] for r in owned.journal()] == ["preview", "lookup", "write", "lookup"]
    assert owned.counts() == (1, 1)


async def test_bad_absence_response_cannot_license_a_put(
    monkeypatch: pytest.MonkeyPatch, owned: OwnedService
) -> None:
    case = await prepared(monkeypatch, owned)
    original: Any = owned.server.RequestHandlerClass

    def invalid_absence(self: Any, status: int, body: dict[str, Any]) -> None:
        original.reply(self, status, {"error": "not an absence proof"} if status == 404 else body)

    owned.server.RequestHandlerClass = type(
        "OwnedInvalidAbsence", (original,), {"reply": invalid_absence}
    )
    with pytest.raises(PublicationOutcomeUnknown, match="response_contract"):
        await case.gateway.publish(case.subject, case.intent)
    assert owned.counts() == (0, 0)
    assert [r["phase"] for r in owned.journal()] == ["preview", "lookup"]


async def test_real_parallel_retries_still_have_one_physical_write(
    monkeypatch: pytest.MonkeyPatch, owned: OwnedService
) -> None:
    case = await prepared(monkeypatch, owned)
    results = await asyncio.gather(
        *(case.gateway.publish(case.subject, case.intent) for _ in range(4))
    )
    assert all(r.value == results[0].value for r in results) and owned.counts() == (1, 1)


async def test_preview_and_written_receipt_survive_two_real_process_restarts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = DocumentStore(tmp_path / "owned-publication-process", create=True)
    with source_process(store.path.parent, publications=True) as (origin, first):
        case = await PublicationCase.create(monkeypatch, origin)
        observed = await case.gateway.preview(case.subject, case.intent)
        assert isinstance(observed.value, DocumentPublicationPreview)
        port = urlsplit(origin).port
        assert port is not None
    assert first.poll() == 0
    case.grant(observed.value)
    with source_process(store.path.parent, publications=True, port=port) as (again, second):
        assert again == origin and second.pid != first.pid
        committed = await case.gateway.publish(case.subject, case.intent)
    with source_process(store.path.parent, publications=True, port=port) as (again, third):
        assert third.pid != second.pid and again == origin
        current = await case.gateway.lookup(case.subject, case.intent)
        assert current is not None and current.value == committed.value
        assert (await case.gateway.publish(case.subject, case.intent)).value == committed.value
    with store.connect() as connection:
        assert connection.execute("SELECT count(*) FROM publications").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM publication_receipts").fetchone()[0] == 1
        assert (
            connection.execute(
                "SELECT count(*) FROM publication_journal WHERE phase='write'"
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize("mode", ["redirect", "encoding", "type", "large", "duplicate"])
async def test_bounded_transport_refuses_bad_real_responses_without_writes(
    monkeypatch: pytest.MonkeyPatch, owned: OwnedService, mode: str
) -> None:
    case = await PublicationCase.create(monkeypatch, owned.origin)
    original: Any = owned.server.RequestHandlerClass

    def invalid(self: Any, status: int, body: dict[str, Any]) -> None:
        raw = b"x" * 9000 if mode == "large" else b'{"operation_id":null,"operation_id":null}'
        self.send_response(302 if mode == "redirect" else status)
        self.send_header("Content-Type", "text/plain" if mode == "type" else "application/json")
        self.send_header("Content-Encoding", "gzip" if mode == "encoding" else "identity")
        self.send_header("Content-Length", str(len(raw)))
        if mode == "redirect":
            self.send_header("Location", owned.origin + "/must-not-follow")
        self.end_headers()
        self.wfile.write(raw)

    owned.server.RequestHandlerClass = type(
        "OwnedMalformedResponse", (original,), {"reply": invalid}
    )
    with pytest.raises(PublicationOutcomeUnknown):
        await case.gateway.preview(case.subject, case.intent)
    assert len(owned.journal()) == 1 and not owned.store.attempts() and owned.counts() == (0, 0)


async def test_default_read_only_service_has_no_publication_write_endpoint(tmp_path: Path) -> None:
    import httpx

    store = DocumentStore(tmp_path / "owned-read-only-service", create=True)
    with running_server(store, "fixture-only") as server:
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.put(
                f"http://127.0.0.1:{server.server_port}/v1/publications/example", json={}
            )
            assert response.status_code == 405
    with store.connect() as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM sqlite_master WHERE name='publications'"
            ).fetchone()[0]
            == 0
        )


async def test_actual_artifact_bytes_are_rechecked_before_preview(
    monkeypatch: pytest.MonkeyPatch, owned: OwnedService
) -> None:
    case = await PublicationCase.create(monkeypatch, owned.origin)
    actual = case.fixture.d.m.sources[0]
    case.artifacts.download_bounded.return_value = replace(actual, content=b"x" * actual.size_bytes)
    with pytest.raises(PublicationRejected, match="source_bytes_mismatch"):
        await case.gateway.preview(case.subject, case.intent)
    assert not owned.journal() and owned.counts() == (0, 0)


async def test_expired_automatic_approval_credit_blocks_before_a_put(
    monkeypatch: pytest.MonkeyPatch, owned: OwnedService
) -> None:
    case = await prepared(monkeypatch, owned)
    execution = case.authority.permit.approval_execution
    assert execution is not None
    later = execution.deadline + timedelta(seconds=1)
    monkeypatch.setattr(document_publications, "datetime", SimpleNamespace(now=lambda _: later))
    with pytest.raises(PublicationRejected, match="approval_witness"):
        await case.gateway.publish(case.subject, case.intent)
    assert [r["phase"] for r in owned.journal()] == ["preview"] and owned.counts() == (0, 0)
