"""Owned SQLite admission/receipt invariants, without formal Task or model observations."""

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.service_fences import ServiceAdmissionSeal, ServiceFenceInput
from gridcrew_testing.m3_documents import DocumentStore
from gridcrew_testing.m3_fences import AdmissionFenceStore, admission_fenced
from gridcrew_testing.m3_journals import JournalStore
from gridcrew_testing.m3_publications import PublicationStore


def fixture(root: Path) -> tuple[DocumentStore, JournalStore, AdmissionFenceStore, bytes]:
    documents = DocumentStore(root / "owned", create=True)
    documents.import_preparation(Path("tests/fixtures/m3_parallel/synthetic_dataset.json"))
    PublicationStore(documents)
    owner = uuid4()
    journals = JournalStore(
        documents,
        {"tenant_id": str(uuid4()), "organization_id": str(uuid4()), "workspace_id": str(uuid4())},
        exclusive_owner=str(owner),
    )
    fence = AdmissionFenceStore(journals, str(owner))
    request = ServiceFenceInput(
        request_key="owned.seal",
        exclusive_owner=owner,
        expected_instance_id=UUID(journals._identity),
        expected_scope=AssetScopeContract.model_validate(journals._scope),
    )
    return documents, journals, fence, request.model_dump_json().encode()


def test_admitted_receipt_precedes_atomic_seal_and_late_requests_remain_visible(
    tmp_path: Path,
) -> None:
    documents, _journals, fence, raw = fixture(tmp_path)
    assert documents.read("before.seal", "source.alpha", 1)[0] == 200
    sealed = ServiceAdmissionSeal.model_validate(fence.seal(raw))
    assert sealed.document_end_sequence == 1 and sealed.business_rows[1] == 1
    assert documents.read("after.seal", "source.alpha", 1)[0] == 423
    assert documents.read("before.seal", "source.alpha", 1)[0] == 423
    assert [r["status"] for r in documents.attempts()] == [200, 423, 423]
    assert ServiceAdmissionSeal.model_validate(fence.seal(raw)) == sealed
    with documents.connect() as c:
        assert c.execute("SELECT count(*) FROM receipts").fetchone()[0] == 1
        assert admission_fenced(c)


@pytest.mark.parametrize("field", ["exclusive_owner", "expected_instance_id", "request_key"])
def test_wrong_owner_instance_or_changed_seal_key_cannot_take_over(
    tmp_path: Path, field: str
) -> None:
    documents, _, fence, raw = fixture(tmp_path)
    original = fence.seal(raw)
    wrong = json.loads(raw)
    wrong[field] = str(uuid4()) if field != "request_key" else "different.key"
    with pytest.raises(ValueError):
        fence.seal(json.dumps(wrong).encode())
    assert fence.seal(raw) == original
    assert not documents.attempts()


def test_used_shared_source_cannot_be_claimed_after_traffic(tmp_path: Path) -> None:
    source = DocumentStore(tmp_path / "shared", create=True)
    journals = JournalStore(
        source, {"tenant_id": str(uuid4()), "organization_id": None, "workspace_id": None}
    )
    source.read("existing.traffic", "missing", 1)
    with pytest.raises(ValueError, match="before source traffic"):
        AdmissionFenceStore(journals, str(uuid4()))
    with source.connect() as c:
        assert not admission_fenced(c)


def test_existing_shared_identity_cannot_be_promoted_even_before_first_request(
    tmp_path: Path,
) -> None:
    source = DocumentStore(tmp_path / "unclaimed", create=True)
    scope = {"tenant_id": str(uuid4()), "organization_id": None, "workspace_id": None}
    journals = JournalStore(source, scope)
    original = journals._identity_bytes()
    with pytest.raises(ValueError, match="cannot be promoted"):
        JournalStore(source, scope, exclusive_owner=str(uuid4()))
    assert journals._identity_bytes() == original


@pytest.mark.parametrize("field", ["exclusive_owner", "expected_instance_id", "expected_scope"])
def test_owner_instance_and_scope_are_checked_before_mutating_admission(
    tmp_path: Path, field: str
) -> None:
    documents, _, fence, raw = fixture(tmp_path)
    bad = json.loads(raw)
    bad[field] = (
        str(uuid4()) if field != "expected_scope" else {**bad[field], "tenant_id": str(uuid4())}
    )
    with pytest.raises(ValueError):
        fence.seal(json.dumps(bad).encode())
    with documents.connect() as c:
        assert not admission_fenced(c)
    assert documents.read("still.open", "source.alpha", 1)[0] == 200


@pytest.mark.parametrize("operation", ["reopen", "delete", "second_owner", "raw_receipt_insert"])
def test_source_database_itself_rejects_reopen_and_business_mutation(
    tmp_path: Path, operation: str
) -> None:
    documents, _, fence, raw = fixture(tmp_path)
    fence.seal(raw)
    with pytest.raises(sqlite3.IntegrityError), documents.connect() as c:
        if operation == "reopen":
            c.execute("UPDATE source_admission SET receipt=NULL")
        elif operation == "delete":
            c.execute("DELETE FROM source_admission")
        elif operation == "second_owner":
            c.execute(
                "INSERT INTO source_admission SELECT 'other',instance,tables_json,"
                "registered_at,receipt FROM source_admission"
            )
        else:
            c.execute("INSERT INTO receipts VALUES ('new','source.alpha',1,'fake','{}')")
    assert documents.read("still.closed", "source.alpha", 1)[0] == 423


def test_reopen_preserves_seal_even_without_exposing_control_endpoint(tmp_path: Path) -> None:
    documents, journals, fence, raw = fixture(tmp_path)
    first = fence.seal(raw)
    reopened = DocumentStore(documents.path.parent)
    current = JournalStore(reopened, journals._scope)
    same = AdmissionFenceStore(current, fence.owner)
    assert same.seal(raw) == first
    assert reopened.read("after.restart", "source.alpha", 1)[0] == 423
    with pytest.raises(ValueError):
        AdmissionFenceStore(current, str(uuid4()))


def test_missing_durable_guard_cannot_produce_a_seal_receipt(tmp_path: Path) -> None:
    documents, _, fence, raw = fixture(tmp_path)
    with documents.connect() as c:
        c.execute("DROP TRIGGER receipts_admission_fence")
    with pytest.raises(sqlite3.IntegrityError, match="guards unavailable"):
        fence.seal(raw)


@pytest.mark.parametrize(
    "table",
    ["documents", "receipts", "publication_previews", "publications", "publication_receipts"],
)
def test_every_business_table_has_an_actual_sql_fence(tmp_path: Path, table: str) -> None:
    documents, _, fence, raw = fixture(tmp_path)
    fence.seal(raw)
    with (
        pytest.raises(sqlite3.IntegrityError, match="source admission fenced"),
        documents.connect() as c,
    ):
        c.execute(f"INSERT INTO {table} DEFAULT VALUES")


def test_fence_waits_for_actual_preexisting_business_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    documents, _, fence, raw = fixture(tmp_path)
    ready, release = threading.Event(), threading.Event()
    original = documents.connect

    @contextmanager
    def delayed():  # type: ignore[no-untyped-def]
        with original() as c:
            yield c
            if threading.current_thread().name.startswith("owned-business"):
                ready.set()
                assert release.wait(3)

    monkeypatch.setattr(documents, "connect", delayed)
    with (
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="owned-business") as business,
        ThreadPoolExecutor(max_workers=1) as control,
    ):
        read = business.submit(documents.read, "in.flight", "source.alpha", 1)
        assert ready.wait(3)
        seal = control.submit(fence.seal, raw)
        assert not seal.done()
        release.set()
        assert read.result(timeout=3)[0] == 200
        receipt = ServiceAdmissionSeal.model_validate(seal.result(timeout=3))
    assert receipt.document_end_sequence == 1 and receipt.business_rows[1] == 1
    assert documents.read("late.after.commit", "source.alpha", 1)[0] == 423
