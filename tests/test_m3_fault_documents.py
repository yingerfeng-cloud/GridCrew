"""Temporary synthetic-store tests, no live service or GridCrew resource mutation."""

import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_contracts.prior_fault_observations import PriorFaultDocumentFailureV1
from gridcrew_testing.m3_fault_documents import FaultDocumentStoreV1, FaultDocumentVersionV1
from gridcrew_testing.m3_fences import REQUEST, AdmissionFenceStore
from gridcrew_testing.m3_journals import JournalStore


@pytest.fixture
def fault_store(tmp_path: Path) -> FaultDocumentStoreV1:
    content = b'{"records":[{"value":1}]}'
    sha = hashlib.sha256(content).hexdigest()
    store = FaultDocumentStoreV1(
        tmp_path / "source",
        create=True,
        faults=(FaultDocumentVersionV1("file.single", 1, sha),),
    )
    preparation = tmp_path / "preparation.json"
    preparation.write_text(
        json.dumps(
            {
                "status": "software_preparation_not_frozen_not_run",
                "fixtures": [
                    {
                        "provenance": "local_synthetic_preparation",
                        "fixture_key": key,
                        "version": 1,
                        "media_type": "application/json",
                        "content_utf8": content.decode(),
                        "byte_length": len(content),
                        "checksum": sha,
                    }
                    for key in ("file.single", "file.other")
                ],
            }
        )
    )
    assert store.import_preparation(preparation) == 2
    return store


def test_selected_version_returns_real_typed_failure_and_original_journal(
    fault_store: FaultDocumentStoreV1,
) -> None:
    status, body = fault_store.read("fault.case.1", "file.single", 1)
    assert status == 503
    fault = PriorFaultDocumentFailureV1.model_validate(body)
    assert (fault.status, fault.request_key, fault.document_key) == (
        503,
        "fault.case.1",
        "file.single",
    )
    assert "content_base64" not in body and "receipt_id" not in body
    with fault_store.connect() as c:
        rows = c.execute("SELECT * FROM journal").fetchall()
        assert len(rows) == 1 and rows[0]["status"] == 503 and rows[0]["receipt_id"] is None
        assert c.execute("SELECT count(*) FROM receipts").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM documents").fetchone()[0] == 2


def test_unselected_version_keeps_original_200_receipt_and_fault_never_reuses_success(
    fault_store: FaultDocumentStoreV1,
) -> None:
    status, body = fault_store.read("original.case.1", "file.other", 1)
    assert status == 200 and body["receipt_id"]
    assert fault_store.read("original.case.1", "file.single", 1) == (
        409,
        {"error": "request_key_conflict"},
    )
    assert fault_store.read("fault.missing", "file.single", 2) == (
        404,
        {"error": "document_version_missing"},
    )


def test_exact_selected_checksum_cannot_claim_a_different_stored_version(
    fault_store: FaultDocumentStoreV1,
) -> None:
    mismatched = FaultDocumentStoreV1(
        fault_store.path.parent,
        faults=(FaultDocumentVersionV1("file.single", 1, "f" * 64),),
    )
    assert mismatched.read("fault.badpin", "file.single", 1) == (
        500,
        {"error": "stored_document_invalid"},
    )


def test_existing_admission_fence_blocks_fault_and_ordinary_reads(
    fault_store: FaultDocumentStoreV1,
) -> None:
    owner = str(uuid4())
    scope = {
        "tenant_id": str(uuid4()),
        "organization_id": str(uuid4()),
        "workspace_id": str(uuid4()),
    }
    journals = JournalStore(fault_store, scope, exclusive_owner=owner)
    fences = AdmissionFenceStore(journals, owner)
    seal = fences.seal(
        json.dumps(
            {
                "profile": REQUEST,
                "request_key": "seal.software",
                "exclusive_owner": owner,
                "expected_instance_id": journals._identity,
                "expected_scope": journals._scope,
            }
        ).encode()
    )
    for key in ("file.single", "file.other"):
        assert fault_store.read("sealed." + key, key, 1) == (
            423,
            {"error": "source_admission_fenced"},
        )
    with fault_store.connect() as c:
        assert c.execute("SELECT count(*) FROM receipts").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM documents").fetchone()[0] == seal["business_rows"][0]
        assert [r[0] for r in c.execute("SELECT status FROM journal")] == [423, 423]


@pytest.mark.parametrize(
    "changes",
    [
        {"document_version": True},
        {"document_version": 0},
        {"document_key": "../file"},
        {"expected_checksum": "F" * 64},
    ],
)
def test_fault_selector_requires_exact_bounded_immutable_version(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        FaultDocumentVersionV1(
            **{
                "document_key": "file.single",
                "document_version": 1,
                "expected_checksum": "c" * 64,
                **changes,
            }
        )
