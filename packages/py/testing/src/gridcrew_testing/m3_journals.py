"""Independent owned-source journal snapshots, without GridCrew contracts or task state."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID, uuid4

ROUTE = "/v1/acceptance/journal-snapshot"
PROFILE = "gridcrew.synthetic.service-journal.snapshot.v1"
REQUEST = "gridcrew.synthetic.service-journal.request.v1"
VERSION = "gridcrew.synthetic-document-service.v1"
IDENTITY = "gridcrew.synthetic-journal-store.v1"
EXCLUSIVE_IDENTITY = "gridcrew.synthetic-journal-store.exclusive.v1"
APPLICATION_ID = 0x47524333


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate journal member")
        value[key] = item
    return value


def _json(raw: bytes, maximum: int) -> dict[str, Any]:
    if not 1 <= len(raw) <= maximum:
        raise ValueError("journal JSON size")
    try:
        value = json.loads(
            raw,
            object_pairs_hook=_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite journal")),
        )
    except RecursionError:
        raise ValueError("journal JSON nesting exceeds parser bounds") from None
    if not isinstance(value, dict):
        raise ValueError("journal object required")
    return value


def _scope(value: dict[str, Any]) -> None:
    if not isinstance(value, dict) or set(value) != {
        "tenant_id",
        "organization_id",
        "workspace_id",
    }:
        raise ValueError("exact source scope required")
    for item in value.values():
        if item is not None and (
            not isinstance(item, str) or str(UUID(item)) != item or not UUID(item).int
        ):
            raise ValueError("canonical source scope required")
    if value["tenant_id"] is None or (
        value["workspace_id"] is not None and value["organization_id"] is None
    ):
        raise ValueError("source scope hierarchy required")


class Source(Protocol):
    path: Path

    def connect(self) -> AbstractContextManager[sqlite3.Connection]: ...


class JournalStore:
    def __init__(
        self, source: Source, scope: dict[str, Any], *, exclusive_owner: str | None = None
    ) -> None:
        _scope(scope)
        if exclusive_owner is not None and (
            str(UUID(exclusive_owner)) != exclusive_owner or not UUID(exclusive_owner).int
        ):
            raise ValueError("Canonical exclusive source owner required")
        self.source = source
        self._path = source.path.parent / "journal-identity.json"
        if not self._path.exists():
            value = {"profile": IDENTITY, "instance_id": str(uuid4()), "scope": scope}
            if exclusive_owner is not None:
                value.update(profile=EXCLUSIVE_IDENTITY, exclusive_owner=exclusive_owner)
            raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
            try:
                fd = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(raw)
        raw = self._identity_bytes()
        value = _json(raw, 2048)
        owner = value.get("exclusive_owner")
        expected = {"profile", "instance_id", "scope"} | (
            {"exclusive_owner"} if owner is not None else set()
        )
        if (
            set(value) != expected
            or value["profile"] != (EXCLUSIVE_IDENTITY if owner is not None else IDENTITY)
            or value["scope"] != scope
        ):
            raise ValueError("journal instance scope differs")
        if owner is not None and (
            not isinstance(owner, str) or str(UUID(owner)) != owner or not UUID(owner).int
        ):
            raise ValueError("Journal exclusive owner invalid")
        if exclusive_owner is not None and owner != exclusive_owner:
            raise ValueError("Journal exclusive owner differs; shared identity cannot be promoted")
        self._exclusive_owner = owner
        identity = value["instance_id"]
        if (
            not isinstance(identity, str)
            or str(UUID(identity)) != identity
            or not UUID(identity).int
        ):
            raise ValueError("journal instance identity invalid")
        self._identity, self._scope, self._identity_hash = (
            identity,
            dict(scope),
            hashlib.sha256(raw).hexdigest(),
        )

    def _identity_bytes(self) -> bytes:
        descriptor = os.open(self._path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_mode & 0o077
                or not 1 <= info.st_size <= 2048
            ):
                raise ValueError("journal identity requires a private regular file")
            return stream.read(2049)

    def snapshot(self, raw: bytes) -> dict[str, Any]:
        value = _json(raw, 4096)
        if set(value) != {
            "profile",
            "request_key",
            "after_document_sequence",
            "after_publication_sequence",
            "through_document_sequence",
            "through_publication_sequence",
            "expected_instance_id",
            "limit",
        }:
            raise ValueError("journal request members differ")
        if (
            value["profile"] != REQUEST
            or not isinstance(value["request_key"], str)
            or not 1 <= len(value["request_key"]) <= 256
            or any(
                c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:-"
                for c in value["request_key"]
            )
        ):
            raise ValueError("journal request identity invalid")
        if (
            value["expected_instance_id"] not in (None, self._identity)
            or hashlib.sha256(self._identity_bytes()).hexdigest() != self._identity_hash
        ):
            raise ValueError("journal instance changed")
        limit = value["limit"]
        if type(limit) is not int or not 1 <= limit <= 128:
            raise ValueError("journal page limit invalid")
        with self.source.connect() as connection:
            connection.execute("BEGIN")
            if (
                connection.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                or connection.execute("PRAGMA user_version").fetchone()[0] != 1
            ):
                raise sqlite3.IntegrityError("journal source markers invalid")
            tables = {
                r[0]
                for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            publication_tables = {
                "publication_previews",
                "publications",
                "publication_receipts",
                "publication_journal",
            }
            if publication_tables & tables and not publication_tables <= tables:
                raise sqlite3.IntegrityError("publication journal schema incomplete")
            triggers = {
                r[0]
                for r in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
            }
            required = {
                "journal_no_update",
                "journal_no_delete",
                "receipt_no_update",
                "receipt_no_delete",
            }
            if publication_tables <= tables:
                required |= {
                    f"{table}_no_{action}"
                    for table in publication_tables
                    for action in ("update", "delete")
                }
            if not required <= triggers:
                raise sqlite3.IntegrityError("journal append-only guards unavailable")
            ends = []
            batches = []
            for kind, table, head_query, rows_query in (
                (
                    "document",
                    "journal",
                    "SELECT coalesce(max(sequence),0) FROM journal",
                    "SELECT * FROM journal WHERE sequence>? AND sequence<=? "
                    "ORDER BY sequence LIMIT ?",
                ),
                (
                    "publication",
                    "publication_journal",
                    "SELECT coalesce(max(sequence),0) FROM publication_journal",
                    "SELECT * FROM publication_journal WHERE sequence>? AND sequence<=? "
                    "ORDER BY sequence LIMIT ?",
                ),
            ):
                after = value[f"after_{kind}_sequence"]
                through = value[f"through_{kind}_sequence"]
                if (
                    type(after) is not int
                    or not 0 <= after <= 9223372036854775807
                    or (
                        through is not None
                        and (
                            type(through) is not int or not after <= through <= 9223372036854775807
                        )
                    )
                ):
                    raise ValueError("journal cursor invalid")
                head = connection.execute(head_query).fetchone()[0] if table in tables else 0
                end = head if through is None else through
                if not after <= end <= head:
                    raise ValueError("journal cursor exceeds actual source prefix")
                rows = (
                    list(
                        connection.execute(
                            rows_query,
                            (after, end, limit),
                        )
                    )
                    if table in tables
                    else []
                )
                if [r["sequence"] for r in rows] != list(
                    range(after + 1, after + 1 + len(rows))
                ) or (len(rows) < limit and (rows[-1]["sequence"] if rows else after) != end):
                    raise sqlite3.IntegrityError("journal prefix has a gap")
                batch = [
                    self._document(connection, r)
                    if kind == "document"
                    else self._publication(connection, r)
                    for r in rows
                ]
                ends.append(end)
                batches.append(batch)
            nexts = [
                batch[-1]["sequence"] if batch else value[f"after_{kind}_sequence"]
                for kind, batch in zip(("document", "publication"), batches, strict=True)
            ]
            output = {
                "profile": PROFILE,
                "service_version": VERSION,
                "instance_id": self._identity,
                "scope": self._scope,
                "request": value,
                "document_end_sequence": ends[0],
                "publication_end_sequence": ends[1],
                "next_document_sequence": nexts[0],
                "next_publication_sequence": nexts[1],
                "document_entries": batches[0],
                "publication_entries": batches[1],
                "complete": nexts == ends,
                "captured_at": datetime.now(UTC).isoformat(),
            }
            if self._exclusive_owner is not None:
                output["exclusive_owner"] = self._exclusive_owner
            if len(json.dumps(output, ensure_ascii=False).encode()) > 1048576:
                raise ValueError("journal response byte limit")
            return output

    @staticmethod
    def _document(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        output = dict(row)
        output["document_version"] = output.pop("version")
        receipt = (
            connection.execute(
                "SELECT * FROM receipts WHERE receipt_id=?", (row["receipt_id"],)
            ).fetchone()
            if row["receipt_id"]
            else None
        )
        digest = None
        if row["status"] == 200:
            if receipt is None or (
                receipt["request_key"],
                receipt["document_key"],
                receipt["version"],
            ) != (row["request_key"], row["document_key"], row["version"]):
                raise sqlite3.IntegrityError("document journal receipt unavailable")
            body = receipt["body"].encode()
            _json(body, 98304)
            digest = hashlib.sha256(body).hexdigest()
        output["receipt_sha256"] = digest
        return output

    def _publication(self, connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        output = dict(row)
        preview = (
            connection.execute(
                "SELECT * FROM publication_previews WHERE operation_id=?", (row["operation_id"],)
            ).fetchone()
            if row["operation_id"]
            else None
        )
        task = None
        if preview is not None:
            intent = _json(preview["intent"].encode(), 8192)
            child_scope = intent.get("scope")
            if not isinstance(child_scope, dict) or any(
                self._scope[key] is not None and child_scope.get(key) != self._scope[key]
                for key in ("tenant_id", "organization_id", "workspace_id")
            ):
                raise sqlite3.IntegrityError("publication belongs to another journal scope")
            task = intent.get("task_id")
        receipt = None
        content = None
        if row["status"] == 200:
            if row["phase"] == "preview":
                receipt = preview
            else:
                receipt = connection.execute(
                    "SELECT * FROM publication_receipts WHERE operation_id=?",
                    (row["operation_id"],),
                ).fetchone()
                physical = connection.execute(
                    "SELECT * FROM publications WHERE operation_id=?", (row["operation_id"],)
                ).fetchone()
                if physical is None:
                    raise sqlite3.IntegrityError("publication journal bytes unavailable")
                content = hashlib.sha256(physical["content"]).hexdigest()
                if content != physical["checksum"]:
                    raise sqlite3.IntegrityError("publication journal content checksum differs")
            if receipt is None:
                raise sqlite3.IntegrityError("publication journal receipt unavailable")
            body = _json(receipt["body"].encode(), 8192)
            if body.get("receipt_id") != row["receipt_id"]:
                raise sqlite3.IntegrityError("publication journal receipt identity differs")
            digest = hashlib.sha256(
                json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        else:
            digest = None
        output.update(receipt_sha256=digest, content_sha256=content, task_id=task)
        return output
