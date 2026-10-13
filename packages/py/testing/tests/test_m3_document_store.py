"""Real persisted source bytes and SQLite journal; no GridCrew evaluation identity."""

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from gridcrew_testing.m3_documents import DocumentStore

PREPARATION = (
    Path(__file__).resolve().parents[4] / "tests/fixtures/m3_parallel/synthetic_dataset.json"
)


@pytest.fixture
def source(tmp_path: Path) -> DocumentStore:
    store = DocumentStore(tmp_path / "owned-source", create=True)
    assert store.import_preparation(PREPARATION) == 20
    return store


def test_two_real_versions_and_receipts_survive_reopen(source: DocumentStore) -> None:
    first_status, first = source.read("read.first", "source.alpha", 1)
    second_status, second = source.read("read.second", "source.alpha", 2)
    assert first_status == second_status == 200
    assert first["checksum"] != second["checksum"]
    reopened = DocumentStore(source.path.parent)
    assert reopened.read("read.first", "source.alpha", 1) == (200, first)
    assert reopened.read("read.first", "source.alpha", 2)[0] == 409
    assert len(reopened.attempts()) == 4
    assert reopened.attempts()[0]["receipt_id"] == reopened.attempts()[2]["receipt_id"]


def test_duplicate_import_preserves_original_data_time_and_receipt(source: DocumentStore) -> None:
    first = source.read("read.first", "source.alpha", 1)
    assert source.import_preparation(PREPARATION) == 20
    assert source.read("read.first", "source.alpha", 1) == first


def test_imported_bytes_are_exact_and_missing_version_has_no_fallback(
    source: DocumentStore,
) -> None:
    value = json.loads(PREPARATION.read_text())
    with source.connect() as connection:
        for item in value["fixtures"]:
            row = connection.execute(
                "SELECT * FROM documents WHERE document_key=? AND version=?",
                (item["fixture_key"], item["version"]),
            ).fetchone()
            assert row is not None
            assert row["content"] == item["content_utf8"].encode()
            assert hashlib.sha256(row["content"]).hexdigest() == row["checksum"]
    assert source.read("read.missing", "source.alpha", 3)[0] == 404


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE documents SET checksum='changed'",
        "DELETE FROM documents",
        "UPDATE receipts SET body='{}'",
        "DELETE FROM receipts",
        "UPDATE journal SET status=200",
        "DELETE FROM journal",
    ],
)
def test_source_history_is_append_only(source: DocumentStore, statement: str) -> None:
    source.read("read.first", "source.alpha", 1)
    with source.connect() as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute(statement)


def test_changed_import_never_overwrites_existing_version(
    source: DocumentStore, tmp_path: Path
) -> None:
    value = json.loads(PREPARATION.read_text())
    item = value["fixtures"][0]
    item["content_utf8"] += "changed"
    raw = item["content_utf8"].encode()
    item["checksum"], item["byte_length"] = hashlib.sha256(raw).hexdigest(), len(raw)
    modified = tmp_path / "modified.json"
    modified.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="immutable document version"):
        source.import_preparation(modified)
    assert source.read("read.original", "source.alpha", 1)[1]["checksum"] != item["checksum"]


def test_corrupt_bytes_do_not_produce_a_successful_receipt(source: DocumentStore) -> None:
    with source.connect() as connection:
        connection.execute("DROP TRIGGER document_no_update")  # Owned fault injection only.
        connection.execute(
            "UPDATE documents SET content=? WHERE document_key=? AND version=1",
            (b"damaged", "source.alpha"),
        )
    assert source.read("read.damaged", "source.alpha", 1)[0] == 500
    with source.connect() as connection:
        assert connection.execute("SELECT count(*) FROM receipts").fetchone()[0] == 0


def test_foreign_or_public_storage_is_not_initialized(tmp_path: Path) -> None:
    root = tmp_path / "foreign"
    root.mkdir(mode=0o700)
    path = root / "documents.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE foreign_data (value TEXT)")
    path.chmod(0o600)
    original = path.read_bytes()
    with pytest.raises(ValueError, match="ownership or schema"):
        DocumentStore(root)
    assert path.read_bytes() == original
    root.chmod(0o755)
    with pytest.raises(ValueError, match="private real directory"):
        DocumentStore(root)


def test_invalid_import_is_atomic_and_has_no_enterprise_references(tmp_path: Path) -> None:
    value = json.loads(PREPARATION.read_text())
    value["fixtures"][-1]["checksum"] = "0" * 64
    damaged = tmp_path / "damaged.json"
    damaged.write_text(json.dumps(value))
    store = DocumentStore(tmp_path / "owned-source", create=True)
    with pytest.raises(ValueError, match="declared size or checksum"):
        store.import_preparation(damaged)
    with store.connect() as connection:
        assert connection.execute("SELECT count(*) FROM documents").fetchone()[0] == 0
        assert {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        } == {"documents", "receipts", "journal", "sqlite_sequence"}
