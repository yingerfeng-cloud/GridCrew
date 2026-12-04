"""Opt-in synthetic 503 adapter over the unchanged document GET/journal/fence protocol.

Only the chosen immutable document versions fail. No GridCrew Task, permission,
model, or evaluation state is stored here. Use the existing make_server with this
store; every physical GET still appends its original-format journal entry.
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

from gridcrew_testing.m3_documents import (
    KEY,
    MAX_DOCUMENT_BYTES,
    REQUEST_KEY,
    VERSION,
    DocumentStore,
    _unique_pairs,
)
from gridcrew_testing.m3_fences import admission_fenced


@dataclass(frozen=True, slots=True)
class FaultDocumentVersionV1:
    document_key: str
    document_version: int
    expected_checksum: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.document_key, str)
            or len(self.document_key) > 128
            or KEY.fullmatch(self.document_key) is None
            or type(self.document_version) is not int
            or not 1 <= self.document_version <= 2147483647
            or len(self.expected_checksum) != 64
            or any(c not in "0123456789abcdef" for c in self.expected_checksum)
        ):
            raise ValueError(
                "Fault injection requires an exact immutable synthetic document version"
            )


class FaultDocumentStoreV1(DocumentStore):
    def __init__(
        self, root: Path, *, faults: tuple[FaultDocumentVersionV1, ...], create: bool = False
    ) -> None:
        if not 1 <= len(faults) <= 256:
            raise ValueError("Fault source requires 1 to 256 selected versions")
        by_key = {(f.document_key, f.document_version): f for f in faults}
        if len(by_key) != len(faults):
            raise ValueError("Fault source contains duplicate versions")
        self._faults: Mapping[tuple[str, int], FaultDocumentVersionV1] = MappingProxyType(by_key)
        super().__init__(root, create=create)

    def import_preparation(self, source: Path) -> int:
        return import_versioned_preparation(self, source)

    def read(self, request_key: str, key: str, version: int) -> tuple[int, dict[str, Any]]:
        fault = self._faults.get((key, version))
        if fault is None:
            return super().read(request_key, key, version)
        if REQUEST_KEY.fullmatch(request_key) is None:
            raise ValueError("Fault request operation key is invalid")
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            observed = datetime.now(UTC).isoformat()
            status: int
            body: dict[str, Any]
            if admission_fenced(connection):
                status, body = 423, {"error": "source_admission_fenced"}
            else:
                document = connection.execute(
                    "SELECT * FROM documents WHERE document_key=? AND version=?", (key, version)
                ).fetchone()
                prior = connection.execute(
                    "SELECT * FROM receipts WHERE request_key=?", (request_key,)
                ).fetchone()
                if prior is not None:
                    status, body = 409, {"error": "request_key_conflict"}
                elif document is None:
                    status, body = 404, {"error": "document_version_missing"}
                elif (
                    document["checksum"] != fault.expected_checksum
                    or hashlib.sha256(document["content"]).hexdigest() != fault.expected_checksum
                    or not 1 <= len(document["content"]) <= MAX_DOCUMENT_BYTES
                ):
                    status, body = 500, {"error": "stored_document_invalid"}
                else:
                    status, body = (
                        503,
                        {
                            "profile": "gridcrew.synthetic-document-fault.v1",
                            "request_key": request_key,
                            "service_version": VERSION,
                            "document_key": key,
                            "document_version": version,
                            "checksum": document["checksum"],
                            "status": 503,
                            "error": "synthetic_document_unavailable",
                            "data_time": document["data_time"],
                        },
                    )
            connection.execute(
                "INSERT INTO journal "
                "(request_key,document_key,version,status,receipt_id,observed_at) "
                "VALUES (?,?,?,?,NULL,?)",
                (request_key, key, version, status, observed),
            )
            return status, body


def import_versioned_preparation(store: DocumentStore, source: Path) -> int:
    """The new fault fixture preserves explicit business time, never import/capture time."""
    if not 1 <= source.stat().st_size <= 2_000_000:
        raise ValueError("Fault source preparation exceeds its bound")
    value = json.loads(source.read_bytes(), object_pairs_hook=_unique_pairs)
    if (
        not isinstance(value, dict)
        or value.get("status") != "software_preparation_not_frozen_not_run"
        or not isinstance(value.get("fixtures"), list)
        or not 1 <= len(value["fixtures"]) <= 256
    ):
        raise ValueError("Explicit synthetic fault document preparation required")
    rows = []
    seen = set()
    for item in value["fixtures"]:
        if not isinstance(item, dict) or item.get("provenance") != "local_synthetic_preparation":
            raise ValueError("Fault source accepts only explicit synthetic documents")
        key, version, media, text, when = (
            item.get(k)
            for k in ("fixture_key", "version", "media_type", "content_utf8", "data_time")
        )
        if (
            not isinstance(key, str)
            or len(key) > 128
            or KEY.fullmatch(key) is None
            or type(version) is not int
            or not 1 <= version <= 2147483647
            or media not in {"text/plain", "application/json"}
            or not isinstance(text, str)
            or not isinstance(when, str)
        ):
            raise ValueError("Fault document identity, bytes or explicit business time invalid")
        observed = datetime.fromisoformat(when)
        if observed.tzinfo is None or observed.utcoffset() != UTC.utcoffset(observed):
            raise ValueError("Fault document business time must be explicit UTC")
        content = text.encode("utf-8")
        checksum = hashlib.sha256(content).hexdigest()
        if (
            not 1 <= len(content) <= MAX_DOCUMENT_BYTES
            or type(item.get("byte_length")) is not int
            or len(content) != item["byte_length"]
            or checksum != item.get("checksum")
            or (key, version) in seen
        ):
            raise ValueError("Fault document bytes/version differ from preparation")
        seen.add((key, version))
        rows.append((key, version, media, content, checksum, when))
    with store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for row in rows:
            previous = connection.execute(
                "SELECT document_key,version,media_type,content,checksum,data_time "
                "FROM documents WHERE document_key=? AND version=?",
                row[:2],
            ).fetchone()
            if previous is None:
                connection.execute("INSERT INTO documents VALUES (?,?,?,?,?,?)", row)
            elif tuple(previous) != row:
                raise ValueError("Immutable fault document differs; no time/content rewrite")
    return len(rows)
