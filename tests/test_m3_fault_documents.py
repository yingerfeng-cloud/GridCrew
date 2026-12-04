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
                        "data_time": "2026-10-24T00:00:00+00:00",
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


def test_two_temporary_http_stores_keep_all20_and_three_fault_document_business_times(
    tmp_path: Path,
) -> None:
    """Actual isolated HTTP/SQLite, not the owned acceptance service or a model/PG check."""
    import httpx
    from gridcrew_testing.m3_documents import running_server

    original = json.loads(Path("tests/fixtures/m3_parallel/synthetic_dataset.json").read_bytes())
    fixtures = original["fixtures"]
    assert len(fixtures) == 20
    for row in fixtures:
        row["data_time"] = "2026-10-24T00:00:00+00:00"
    faults = []
    for role in ("source_cite", "file_verify", "delivery_review"):
        key = "m3.prior." + role + ".s05"
        content = "Synthetic document for " + role + ".\n"
        checksum = hashlib.sha256(content.encode()).hexdigest()
        fixtures.append(
            {
                "fixture_key": key,
                "version": 1,
                "media_type": "text/plain",
                "provenance": "local_synthetic_preparation",
                "content_utf8": content,
                "byte_length": len(content.encode()),
                "checksum": checksum,
                "data_time": "2026-10-25T00:00:00+00:00",
            }
        )
        faults.append(FaultDocumentVersionV1(key, 1, checksum))
    path = tmp_path / "stable-times.json"
    path.write_text(json.dumps(original))
    seen = []
    for number in (1, 2):
        store = FaultDocumentStoreV1(
            tmp_path / f"owned-{number}", faults=tuple(faults), create=True
        )
        assert store.import_preparation(path) == 23
        assert store.import_preparation(path) == 23
        with (
            running_server(store, "software-only-token") as server,
            httpx.Client(trust_env=False) as client,
        ):
            origin = f"http://127.0.0.1:{server.server_address[1]}"
            responses = []
            for row in fixtures:
                operation = f"unit.http.{number}.{row['fixture_key']}.{row['version']}"
                response = client.get(
                    origin + f"/v1/documents/{row['fixture_key']}/versions/{row['version']}",
                    headers={
                        "Authorization": "Bearer software-only-token",
                        "X-GridCrew-Request-Key": operation,
                    },
                )
                assert response.status_code == (
                    503 if row["fixture_key"].startswith("m3.prior.") else 200
                )
                body = response.json()
                assert body["checksum"] == row["checksum"] and body["data_time"] == row["data_time"]
                responses.append((row["fixture_key"], row["version"], body["data_time"]))
            seen.append(responses)
        journal = store.attempts()
        assert len(journal) == 23
        assert all(row["observed_at"] != fixtures[0]["data_time"] for row in journal)
    assert seen[0] == seen[1]


@pytest.mark.parametrize(
    "business_time", [None, "not-time", "2026-10-24T00:00:00", "2026-10-24T00:00:00+01:00"]
)
def test_new_fault_import_never_invents_missing_or_invalid_business_time(
    tmp_path: Path,
    business_time: str | None,
) -> None:
    content = "synthetic"
    checksum = hashlib.sha256(content.encode()).hexdigest()
    store = FaultDocumentStoreV1(
        tmp_path / "source", faults=(FaultDocumentVersionV1("file.one", 1, checksum),), create=True
    )
    row = {
        "fixture_key": "file.one",
        "version": 1,
        "media_type": "text/plain",
        "provenance": "local_synthetic_preparation",
        "content_utf8": content,
        "byte_length": len(content),
        "checksum": checksum,
        "data_time": business_time,
    }
    path = tmp_path / "invalid.json"
    path.write_text(
        json.dumps({"status": "software_preparation_not_frozen_not_run", "fixtures": [row]})
    )
    with pytest.raises((ValueError, TypeError)):
        store.import_preparation(path)
    with store.connect() as c:
        assert c.execute("SELECT count(*) FROM documents").fetchone()[0] == 0


def test_new_owned_normal_store_seeding_preserves_version_time_without_changing_normal_service(
    tmp_path: Path,
) -> None:
    from gridcrew_testing.m3_documents import DocumentStore
    from gridcrew_testing.m3_fault_documents import import_versioned_preparation

    document = json.loads(Path("tests/fixtures/m3_parallel/synthetic_dataset.json").read_bytes())
    when = "2026-10-29T16:48:42.766398Z"
    for row in document["fixtures"]:
        row["data_time"] = when
    path = tmp_path / "versioned.json"
    path.write_text(json.dumps(document))
    store = DocumentStore(tmp_path / "new-normal", create=True)
    assert import_versioned_preparation(store, path) == 20
    for row in document["fixtures"]:
        status, body = store.read(
            f"unit.normal.{row['fixture_key']}.{row['version']}", row["fixture_key"], row["version"]
        )
        assert status == 200 and body["data_time"] == when
    document["fixtures"][0]["data_time"] = "2026-10-30T00:00:00Z"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="Immutable"):
        import_versioned_preparation(store, path)
    with store.connect() as connection:
        assert {row[0] for row in connection.execute("SELECT data_time FROM documents")} == {when}
