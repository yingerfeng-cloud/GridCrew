"""Actual owned SQLite protocol facts; human/Registry/Artifact authority is a double."""

import base64
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from gridcrew_contracts.document_publications import (
    DocumentPublicationIntent,
    DocumentPublicationPreview,
    DocumentPublicationWrite,
    publication_checksum,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_testing import m3_publications
from gridcrew_testing.m3_documents import DocumentStore
from gridcrew_testing.m3_publications import PublicationStore

from tests.fixtures.m3_publications import PublicationCase


@pytest.fixture
async def case(monkeypatch: pytest.MonkeyPatch) -> PublicationCase:
    return await PublicationCase.create(monkeypatch, "http://127.0.0.1:18329")


@pytest.fixture
def source(tmp_path: Path) -> DocumentStore:
    return DocumentStore(tmp_path / "publication-source", create=True)


def preview(
    store: PublicationStore, intent: DocumentPublicationIntent
) -> DocumentPublicationPreview:
    status, body = store.preview(
        intent.parameters.publication_key,
        base64.b64encode(assembly_bytes(intent.model_dump(mode="json"))).decode(),
    )
    assert status == 200, body
    result = DocumentPublicationPreview.model_validate(body)
    assert str(result.operation_id) == body["operation_id"]
    return result


def write(case: PublicationCase, result: DocumentPublicationPreview) -> DocumentPublicationWrite:
    return DocumentPublicationWrite(
        intent=case.intent,
        preview_receipt_id=result.receipt_id,
        preview_checksum=publication_checksum(result),
        approval_id=uuid4(),
        approval_subject_digest="a" * 64,
        content_base64=base64.b64encode(case.fixture.d.m.sources[0].content).decode(),
    )


def counts(source: DocumentStore) -> tuple[int, int]:
    with source.connect() as connection:
        return (
            connection.execute("SELECT count(*) FROM publications").fetchone()[0],
            connection.execute("SELECT count(*) FROM publication_receipts").fetchone()[0],
        )


def test_preview_is_read_only_and_same_persisted_receipt_survives_reopen(
    case: PublicationCase, source: DocumentStore
) -> None:
    store = PublicationStore(source)
    first = preview(store, case.intent)
    assert first.current_version == 0 and first.current_checksum is None
    assert counts(source) == (0, 0)
    assert preview(PublicationStore(DocumentStore(source.path.parent)), case.intent) == first
    with source.connect() as connection:
        assert connection.execute("SELECT count(*) FROM publication_previews").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM documents").fetchone()[0] == 0


def test_concurrent_duplicate_writes_have_one_actual_effect_and_durable_exact_receipt(
    case: PublicationCase, source: DocumentStore
) -> None:
    store = PublicationStore(source)
    request = write(case, preview(store, case.intent))
    raw = assembly_bytes(request.model_dump(mode="json"))
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(
            pool.map(lambda _: store.write(case.intent.parameters.publication_key, raw), range(6))
        )
    assert all(r == results[0] and r[0] == 200 for r in results)
    assert counts(source) == (1, 1)
    reopened = PublicationStore(DocumentStore(source.path.parent))
    assert reopened.lookup(str(case.intent.operation_id), case.intent.checksum) == results[0]
    with source.connect() as connection:
        row = connection.execute("SELECT * FROM publications").fetchone()
        assert row["content"] == case.fixture.d.m.sources[0].content
        assert row["checksum"] == case.intent.parameters.source.checksum


def test_changed_parameters_or_approval_cannot_replace_a_completed_operation(
    case: PublicationCase, source: DocumentStore
) -> None:
    store = PublicationStore(source)
    request = write(case, preview(store, case.intent))
    assert (
        store.write(
            case.intent.parameters.publication_key, assembly_bytes(request.model_dump(mode="json"))
        )[0]
        == 200
    )
    changed = request.model_copy(update={"approval_id": uuid4()})
    assert (
        store.write(
            case.intent.parameters.publication_key, assembly_bytes(changed.model_dump(mode="json"))
        )[0]
        == 409
    )
    intent = case.intent.model_copy(
        update={"parameters": case.intent.parameters.model_copy(update={"expected_version": 1})}
    )
    assert intent.operation_id == case.intent.operation_id
    encoded = base64.b64encode(assembly_bytes(intent.model_dump(mode="json"))).decode()
    assert store.preview(intent.parameters.publication_key, encoded)[0] == 409
    assert counts(source) == (1, 1)


def test_old_preview_loses_to_actual_target_change_and_new_operation_previews_real_version(
    case: PublicationCase, source: DocumentStore
) -> None:
    store = PublicationStore(source)
    first = write(case, preview(store, case.intent))
    other_intent = case.intent.model_copy(update={"step_key": "second.publish"})
    second_preview = preview(store, other_intent)
    second = first.model_copy(
        update={
            "intent": other_intent,
            "preview_receipt_id": second_preview.receipt_id,
            "preview_checksum": publication_checksum(second_preview),
        }
    )
    assert (
        store.write(
            case.intent.parameters.publication_key, assembly_bytes(first.model_dump(mode="json"))
        )[0]
        == 200
    )
    assert (
        store.write(
            case.intent.parameters.publication_key, assembly_bytes(second.model_dump(mode="json"))
        )[0]
        == 409
    )
    next_intent = other_intent.model_copy(
        update={
            "step_key": "third.publish",
            "parameters": other_intent.parameters.model_copy(update={"expected_version": 1}),
        }
    )
    assert (
        store.preview(
            other_intent.parameters.publication_key,
            base64.b64encode(assembly_bytes(other_intent.model_dump(mode="json"))).decode(),
        )[0]
        == 409
    )
    current = preview(store, next_intent)
    assert (
        current.current_version == 1
        and current.current_checksum == case.intent.parameters.source.checksum
        and current.next_version == 2
    )
    assert counts(source) == (1, 1)


@pytest.mark.parametrize(
    "mode",
    ["no_preview", "wrong_preview", "wrong_content", "boolean_version", "extra", "duplicate"],
)
def test_invalid_or_unpreviewed_writes_have_zero_effects(
    case: PublicationCase, source: DocumentStore, mode: str
) -> None:
    store = PublicationStore(source)
    result = preview(store, case.intent)
    request = write(case, result).model_dump(mode="json")
    if mode == "no_preview":
        request["intent"]["step_key"] = "unknown.publish"
    elif mode == "wrong_preview":
        request["preview_checksum"] = "0" * 64
    elif mode == "wrong_content":
        request["content_base64"] = base64.b64encode(b"different").decode()
    elif mode == "boolean_version":
        request["intent"]["parameters"]["expected_version"] = False
    elif mode == "extra":
        request["approved"] = True
    raw = assembly_bytes(request)
    if mode == "duplicate":
        raw = b'{"intent":null,"intent":null}'
    status, _ = store.write(case.intent.parameters.publication_key, raw)
    assert status in (400, 409) and counts(source) == (0, 0)


def test_expiry_blocks_new_write_but_completed_physical_receipt_remains_queryable(
    case: PublicationCase, source: DocumentStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = PublicationStore(source)
    request = write(case, preview(store, case.intent))
    expiry = case.intent.expires_at + timedelta(seconds=1)
    clock = SimpleNamespace(now=lambda _: expiry, fromisoformat=datetime.fromisoformat)
    monkeypatch.setattr(m3_publications, "datetime", clock)
    assert (
        store.write(
            case.intent.parameters.publication_key, assembly_bytes(request.model_dump(mode="json"))
        )[0]
        == 410
    )
    assert counts(source) == (0, 0)
    monkeypatch.setattr(m3_publications, "datetime", datetime)
    committed = store.write(
        case.intent.parameters.publication_key, assembly_bytes(request.model_dump(mode="json"))
    )
    assert committed[0] == 200
    monkeypatch.setattr(m3_publications, "datetime", clock)
    assert store.lookup(str(case.intent.operation_id), case.intent.checksum) == committed
    assert (
        store.write(
            case.intent.parameters.publication_key, assembly_bytes(request.model_dump(mode="json"))
        )
        == committed
    )
    assert counts(source) == (1, 1)


@pytest.mark.parametrize(
    "table", ["publication_previews", "publications", "publication_receipts", "publication_journal"]
)
@pytest.mark.parametrize("action", ["UPDATE", "DELETE"])
def test_publication_facts_are_immutable(
    case: PublicationCase, source: DocumentStore, table: str, action: str
) -> None:
    store = PublicationStore(source)
    request = write(case, preview(store, case.intent))
    store.write(
        case.intent.parameters.publication_key, assembly_bytes(request.model_dump(mode="json"))
    )
    column = {
        "publication_previews": "body",
        "publications": "checksum",
        "publication_receipts": "body",
        "publication_journal": "phase",
    }[table]
    statement = (
        f"UPDATE {table} SET {column}='changed'" if action == "UPDATE" else f"DELETE FROM {table}"  # noqa: S608 -- test uses fixed literal tables/columns
    )
    with source.connect() as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute(statement)


def test_corrupt_physical_bytes_do_not_return_a_success_receipt(
    case: PublicationCase, source: DocumentStore
) -> None:
    store = PublicationStore(source)
    request = write(case, preview(store, case.intent))
    store.write(
        case.intent.parameters.publication_key, assembly_bytes(request.model_dump(mode="json"))
    )
    with source.connect() as connection:
        connection.execute("DROP TRIGGER publications_no_update")
        connection.execute("UPDATE publications SET content=?", (b"corrupted",))
    with pytest.raises(sqlite3.IntegrityError):
        store.lookup(str(case.intent.operation_id), case.intent.checksum)
    next_intent = case.intent.model_copy(
        update={
            "step_key": "inspect.corruption",
            "parameters": case.intent.parameters.model_copy(update={"expected_version": 1}),
        }
    )
    with pytest.raises(sqlite3.IntegrityError, match="current publication bytes"):
        store.preview(
            next_intent.parameters.publication_key,
            base64.b64encode(assembly_bytes(next_intent.model_dump(mode="json"))).decode(),
        )


def test_preview_identity_conflict_is_not_a_false_absence(
    case: PublicationCase, source: DocumentStore
) -> None:
    store = PublicationStore(source)
    preview(store, case.intent)
    assert store.lookup(str(case.intent.operation_id), "0" * 64)[0] == 409
    assert store.lookup(str(case.intent.operation_id), case.intent.checksum)[0] == 404
    assert counts(source) == (0, 0)


def test_missing_receipt_with_physical_bytes_is_unknown_not_absent(
    case: PublicationCase, source: DocumentStore
) -> None:
    store = PublicationStore(source)
    request = write(case, preview(store, case.intent))
    store.write(
        case.intent.parameters.publication_key, assembly_bytes(request.model_dump(mode="json"))
    )
    with source.connect() as connection:
        connection.execute("DROP TRIGGER publication_receipts_no_delete")
        connection.execute("DELETE FROM publication_receipts")
    with pytest.raises(sqlite3.IntegrityError, match="no committed receipt"):
        store.lookup(str(case.intent.operation_id), case.intent.checksum)
