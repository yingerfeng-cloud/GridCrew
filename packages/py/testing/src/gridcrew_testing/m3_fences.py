"""Optional irrevocable admission fence for one exclusively owned synthetic instance.

Only protocol receipts/bytes are stored. The opaque owner never advances, polls or
decides GridCrew Tasks, approvals or evaluations. Existing shared sources stay open.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from gridcrew_testing.m3_journals import JournalStore, _json

ROUTE = "/v1/acceptance/seal-admission"
REQUEST = "gridcrew.synthetic.service-admission.request.v1"
PROFILE = "gridcrew.synthetic.service-admission.seal.v1"
TABLES = ("documents", "receipts", "publication_previews", "publications", "publication_receipts")


def admission_fenced(connection: sqlite3.Connection) -> bool:
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_admission'"
    ).fetchone()
    if exists is None:
        return False
    rows = connection.execute("SELECT receipt FROM source_admission").fetchall()
    if len(rows) != 1:
        raise sqlite3.IntegrityError("Source admission identity missing")
    return rows[0][0] is not None


class AdmissionFenceStore:
    def __init__(self, journals: JournalStore, owner: str) -> None:
        if str(UUID(owner)) != owner or not UUID(owner).int:
            raise ValueError("Exclusive source owner must be a canonical opaque identity")
        if journals._exclusive_owner != owner:
            raise ValueError("Exclusive owner must be declared before source traffic")
        self.journals = journals
        with journals.source.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            present = tuple(t for t in TABLES if t in tables)
            if "source_admission" not in tables:
                # An existing used/shared source cannot be retroactively claimed.
                if c.execute("SELECT count(*) FROM journal").fetchone()[0] or (
                    "publication_journal" in tables
                    and c.execute("SELECT count(*) FROM publication_journal").fetchone()[0]
                ):
                    raise ValueError("Exclusive admission must be configured before source traffic")
                c.execute(
                    "CREATE TABLE source_admission (owner TEXT PRIMARY KEY, "
                    "instance TEXT NOT NULL, "
                    "tables_json TEXT NOT NULL, registered_at TEXT NOT NULL, receipt TEXT)"
                )
                c.execute(
                    "INSERT INTO source_admission VALUES (?,?,?,?,NULL)",
                    (owner, journals._identity, json.dumps(present), datetime.now(UTC).isoformat()),
                )
                c.execute(
                    "CREATE TRIGGER source_admission_no_delete BEFORE DELETE ON source_admission "
                    "BEGIN SELECT RAISE(ABORT,'source admission immutable'); END"
                )
                c.execute(
                    "CREATE TRIGGER source_admission_singleton BEFORE INSERT ON source_admission "
                    "BEGIN SELECT RAISE(ABORT,'source admission singleton'); END"
                )
                c.execute(
                    "CREATE TRIGGER source_admission_no_reopen BEFORE UPDATE ON source_admission "
                    "WHEN OLD.receipt IS NOT NULL OR NEW.owner != OLD.owner "
                    "OR NEW.instance != OLD.instance OR NEW.tables_json != OLD.tables_json "
                    "OR NEW.registered_at != OLD.registered_at OR NEW.receipt IS NULL "
                    "BEGIN SELECT RAISE(ABORT,'source admission immutable'); END"
                )
                for table in present:
                    c.execute(
                        f"CREATE TRIGGER {table}_admission_fence BEFORE INSERT ON {table} "  # noqa: S608 -- intersection with fixed TABLES
                        "WHEN (SELECT receipt FROM source_admission) IS NOT NULL "
                        "BEGIN SELECT RAISE(ABORT,'source admission fenced'); END"
                    )
            rows = c.execute("SELECT * FROM source_admission").fetchall()
            if len(rows) != 1 or (
                rows[0]["owner"],
                rows[0]["instance"],
                rows[0]["tables_json"],
            ) != (owner, journals._identity, json.dumps(present)):
                raise ValueError("Exclusive source ownership or admitted tables differ")
        self.owner, self.tables = owner, present
        with journals.source.connect() as c:
            self._guards(c)

    def _guards(self, c: sqlite3.Connection) -> None:
        triggers = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        required = {
            "source_admission_no_delete",
            "source_admission_no_reopen",
            "source_admission_singleton",
        } | {f"{table}_admission_fence" for table in self.tables}
        if not required <= triggers:
            raise sqlite3.IntegrityError("Exclusive source guards unavailable")
        rows = c.execute("SELECT * FROM source_admission").fetchall()
        if len(rows) != 1 or (rows[0]["owner"], rows[0]["instance"], rows[0]["tables_json"]) != (
            self.owner,
            self.journals._identity,
            json.dumps(self.tables),
        ):
            raise sqlite3.IntegrityError("Exclusive source identity changed")

    def _business(self, c: sqlite3.Connection) -> tuple[str, tuple[int, ...]]:
        digest = hashlib.sha256(b"gridcrew.synthetic.business-state.v1\0")
        counts = []
        for table in TABLES:
            count = 0
            digest.update(table.encode() + b"\0")
            if table in self.tables:
                for row in c.execute(f"SELECT * FROM {table} ORDER BY rowid"):  # noqa: S608 -- fixed TABLES
                    count += 1
                    if count > 8192:
                        raise ValueError("Source business row limit")
                    for value in row:
                        raw = (
                            (b"B" + value)
                            if isinstance(value, bytes)
                            else (
                                b"J"
                                + json.dumps(
                                    value, ensure_ascii=False, separators=(",", ":")
                                ).encode()
                            )
                        )
                        digest.update(len(raw).to_bytes(8, "big") + raw)
            counts.append(count)
        return digest.hexdigest(), tuple(counts)

    def seal(self, raw: bytes) -> dict[str, Any]:
        request = _json(raw, 4096)
        if (
            set(request)
            != {
                "profile",
                "request_key",
                "exclusive_owner",
                "expected_instance_id",
                "expected_scope",
            }
            or request["profile"] != REQUEST
            or request["exclusive_owner"] != self.owner
            or request["expected_instance_id"] != self.journals._identity
            or request["expected_scope"] != self.journals._scope
        ):
            raise ValueError("Seal requires the original exclusive source owner/instance")
        key = request["request_key"]
        if (
            not isinstance(key, str)
            or not 1 <= len(key) <= 256
            or any(
                ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:-"
                for ch in key
            )
        ):
            raise ValueError("Seal request key invalid")
        if (
            hashlib.sha256(self.journals._identity_bytes()).hexdigest()
            != self.journals._identity_hash
        ):
            raise ValueError("Source instance changed")
        with self.journals.source.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            self._guards(c)
            row = c.execute("SELECT * FROM source_admission").fetchone()
            assert row is not None
            checksum, counts = self._business(c)
            if row["receipt"] is not None:
                value = _json(row["receipt"].encode(), 16384)
                if (
                    value["request"] != request
                    or value["business_checksum"] != checksum
                    or tuple(value["business_rows"]) != counts
                ):
                    raise ValueError("Sealed source receipt or business state changed")
                return value
            value = {
                "profile": PROFILE,
                "service_version": "gridcrew.synthetic-document-service.v1",
                "instance_id": self.journals._identity,
                "scope": self.journals._scope,
                "request": request,
                "mode": "exclusive_instance_no_reopen",
                "registered_at": row["registered_at"],
                "sealed_at": datetime.now(UTC).isoformat(),
                "document_end_sequence": c.execute(
                    "SELECT coalesce(max(sequence),0) FROM journal"
                ).fetchone()[0],
                "publication_end_sequence": c.execute(
                    "SELECT coalesce(max(sequence),0) FROM publication_journal"
                ).fetchone()[0]
                if "publication_journal"
                in {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                else 0,
                "business_checksum": checksum,
                "business_rows": list(counts),
            }
            c.execute(
                "UPDATE source_admission SET receipt=?",
                (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")),),
            )
            return value
