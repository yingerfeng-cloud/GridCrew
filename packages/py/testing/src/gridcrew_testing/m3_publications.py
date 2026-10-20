"""Independent synthetic publication storage/protocol, without enterprise authority.

Only its owned document service can opt in. SQLite stores target bytes and protocol
receipts, never GridCrew Task/approval state. Human authorization belongs upstream.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import sqlite3
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from gridcrew_testing.m3_fences import admission_fenced

PROFILE = "gridcrew.synthetic.document-publication.http.v1"
VERSION = "gridcrew.synthetic-document-service.v1"
KEY = re.compile(r"[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*")
SHA = re.compile(r"[a-f0-9]{64}")
PREVIEW_ROUTE = re.compile(r"/v1/publications/([a-z0-9._-]+)/preview")
WRITE_ROUTE = re.compile(r"/v1/publications/([a-z0-9._-]+)")
LOOKUP_ROUTE = re.compile(r"/v1/publication-operations/([a-f0-9-]{36})")


def _bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _sha(value: object) -> str:
    return hashlib.sha256(_bytes(value)).hexdigest()


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate member")
        result[key] = value
    return result


def _json(raw: bytes) -> dict[str, Any]:
    if not 1 <= len(raw) <= 131072:
        raise ValueError("protocol byte limit")
    value = json.loads(
        raw,
        object_pairs_hook=_pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite value")),
    )
    if not isinstance(value, dict):
        raise ValueError("object required")
    return value


def _uuid(value: object) -> str:
    if not isinstance(value, str) or str(UUID(value)) != value or UUID(value).int == 0:
        raise ValueError("canonical identity required")
    return value


def _key(value: object) -> str:
    if not isinstance(value, str) or len(value) > 128 or KEY.fullmatch(value) is None:
        raise ValueError("logical key required")
    return value


def _checksum(value: object) -> str:
    if not isinstance(value, str) or SHA.fullmatch(value) is None:
        raise ValueError("checksum required")
    return value


def _version(value: object, *, zero: bool = False) -> int:
    if type(value) is not int or not (0 if zero else 1) <= value <= (
        2147483646 if zero else 2147483647
    ):
        raise ValueError("version required")
    return value


def _scope(value: Any) -> None:
    if not isinstance(value, dict) or set(value) != {
        "tenant_id",
        "organization_id",
        "workspace_id",
    }:
        raise ValueError("scope required")
    for part in value.values():
        if part is not None:
            _uuid(part)
    _uuid(value["tenant_id"])
    if value["workspace_id"] is not None and value["organization_id"] is None:
        raise ValueError("workspace requires organization")


def _intent(value: dict[str, Any]) -> tuple[str, str, str, datetime]:
    if set(value) != {
        "profile",
        "scope",
        "task_id",
        "release",
        "input_revision",
        "input_digest",
        "step_key",
        "tool",
        "connector",
        "environment",
        "target_key",
        "target_checksum",
        "parameters",
        "media_type",
        "size_bytes",
        "expires_at",
    }:
        raise ValueError("intent members differ")
    if value["profile"] != PROFILE or len(_bytes(value)) > 8192:
        raise ValueError("intent profile or size differs")
    _scope(value["scope"])
    scope = value["scope"]
    if scope["organization_id"] is None or scope["workspace_id"] is None:
        raise ValueError("concrete isolated scope required")
    _uuid(value["task_id"])
    for name, kind in (
        ("release", "employee_release"),
        ("tool", "tool"),
        ("connector", "connector"),
        ("environment", "connector_environment"),
    ):
        ref = value[name]
        if (
            not isinstance(ref, dict)
            or set(ref) != {"kind", "scope", "object_id", "version", "checksum", "schema_version"}
            or ref["kind"] != kind
        ):
            raise ValueError("version reference differs")
        _scope(ref["scope"])
        if ref["scope"]["tenant_id"] != scope["tenant_id"] or any(
            ref["scope"][key] not in (None, scope[key])
            for key in ("organization_id", "workspace_id")
        ):
            raise ValueError("scope differs")
        _uuid(ref["object_id"])
        _version(ref["version"])
        _version(ref["schema_version"])
        _checksum(ref["checksum"])
    if type(value["input_revision"]) is not int or not 1 <= value["input_revision"] <= 7:
        raise ValueError("revision differs")
    for name in ("input_digest", "target_checksum"):
        _checksum(value[name])
    for name in ("step_key", "target_key"):
        _key(value[name])
    parameters = value["parameters"]
    if not isinstance(parameters, dict) or set(parameters) != {
        "source",
        "publication_key",
        "expected_version",
    }:
        raise ValueError("parameters differ")
    _key(parameters["publication_key"])
    _version(parameters["expected_version"], zero=True)
    source = parameters["source"]
    if not isinstance(source, dict) or set(source) != {
        "artifact_id",
        "artifact_version",
        "checksum",
    }:
        raise ValueError("source differs")
    _uuid(source["artifact_id"])
    _version(source["artifact_version"])
    _checksum(source["checksum"])
    if (
        value["media_type"] not in ("text/plain", "application/json")
        or type(value["size_bytes"]) is not int
        or not 1 <= value["size_bytes"] <= 65536
    ):
        raise ValueError("content metadata differs")
    if not isinstance(value["expires_at"], str):
        raise ValueError("expiry required")
    expires = datetime.fromisoformat(value["expires_at"])
    if expires.tzinfo is None:
        raise ValueError("aware expiry required")
    key = (
        f"gridcrew.task.document.publication.v1:{scope['tenant_id']}:{value['task_id']}:"
        f"{value['release']['object_id']}:{value['release']['checksum']}:"
        f"{value['input_revision']}:{value['step_key']}"
    )
    target = _sha(
        {
            "scope": scope,
            "target_key": value["target_key"],
            "publication_key": parameters["publication_key"],
        }
    )
    return str(uuid5(NAMESPACE_URL, key)), _sha(value), target, expires


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class SourceStore(Protocol):
    def connect(self) -> AbstractContextManager[sqlite3.Connection]: ...


class PublicationStore:
    def __init__(self, source: SourceStore) -> None:
        self.source = source
        with source.connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS publication_previews (
                    operation_id TEXT PRIMARY KEY, intent_checksum TEXT NOT NULL,
                    intent TEXT NOT NULL, body TEXT NOT NULL, receipt_id TEXT NOT NULL UNIQUE
                );
                CREATE TABLE IF NOT EXISTS publications (
                    target_identity TEXT NOT NULL, version INTEGER NOT NULL,
                    operation_id TEXT NOT NULL UNIQUE, content BLOB NOT NULL,
                    checksum TEXT NOT NULL, media_type TEXT NOT NULL,
                    PRIMARY KEY(target_identity, version)
                );
                CREATE TABLE IF NOT EXISTS publication_receipts (
                    operation_id TEXT PRIMARY KEY, intent_checksum TEXT NOT NULL,
                    write_checksum TEXT NOT NULL, receipt_checksum TEXT NOT NULL, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS publication_journal (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT, phase TEXT NOT NULL,
                    operation_id TEXT, intent_checksum TEXT, status INTEGER NOT NULL,
                    receipt_id TEXT, observed_at TEXT NOT NULL
                );
            """)
            for table in (
                "publication_previews",
                "publications",
                "publication_receipts",
                "publication_journal",
            ):
                for action in ("UPDATE", "DELETE"):
                    connection.execute(
                        f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} "
                        f"BEFORE {action} ON {table} "
                        "BEGIN SELECT RAISE(ABORT, 'publication facts immutable'); END"
                    )

    def _record(
        self,
        connection: sqlite3.Connection,
        phase: str,
        operation: str | None,
        digest: str | None,
        status: int,
        body: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        connection.execute(
            "INSERT INTO publication_journal "
            "(phase,operation_id,intent_checksum,status,receipt_id,observed_at) "
            "VALUES (?,?,?,?,?,?)",
            (phase, operation, digest, status, body.get("receipt_id"), _now()),
        )
        return status, body

    @staticmethod
    def _current(connection: sqlite3.Connection, target: str) -> sqlite3.Row | None:
        row = cast(
            sqlite3.Row | None,
            connection.execute(
                "SELECT * FROM publications WHERE target_identity=? ORDER BY version DESC LIMIT 1",
                (target,),
            ).fetchone(),
        )
        if row is not None and (
            not 1 <= len(row["content"]) <= 65536
            or hashlib.sha256(row["content"]).hexdigest() != row["checksum"]
        ):
            raise sqlite3.IntegrityError("current publication bytes invalid")
        return row

    def preview(self, publication_key: str, encoded: str) -> tuple[int, dict[str, Any]]:
        try:
            if len(encoded) > 10924:
                raise ValueError("intent header limit")
            intent = _json(base64.b64decode(encoded, validate=True))
            operation, digest, target, expires = _intent(intent)
            if publication_key != intent["parameters"]["publication_key"]:
                raise ValueError("target path differs")
        except (ValueError, KeyError, TypeError, binascii.Error, RecursionError):
            with self.source.connect() as connection:
                return self._record(
                    connection, "preview", None, None, 400, {"error": "publication_request_invalid"}
                )
        with self.source.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")

            def record(status: int, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
                return self._record(connection, "preview", operation, digest, status, body)

            if admission_fenced(connection):
                return record(423, {"error": "source_admission_fenced"})

            prior = connection.execute(
                "SELECT * FROM publication_previews WHERE operation_id=?", (operation,)
            ).fetchone()
            if prior is not None and prior["intent_checksum"] != digest:
                return record(409, {"error": "publication_operation_conflict"})
            now = datetime.now(UTC)
            if not now < expires <= now + timedelta(days=1):
                return record(410, {"error": "publication_preview_expired"})
            current = self._current(connection, target)
            version = current["version"] if current is not None else 0
            if version != intent["parameters"]["expected_version"]:
                return record(409, {"error": "publication_target_changed"})
            if prior is not None:
                return record(200, json.loads(prior["body"]))
            body = {
                "profile": PROFILE,
                "service_version": VERSION,
                "operation_id": operation,
                "intent_checksum": digest,
                "receipt_id": str(uuid4()),
                "effect": "read",
                "publication_key": publication_key,
                "current_version": version,
                "current_checksum": current["checksum"] if current is not None else None,
                "next_version": version + 1,
                "source_checksum": intent["parameters"]["source"]["checksum"],
                "size_bytes": intent["size_bytes"],
                "observed_at": _now(),
                "expires_at": intent["expires_at"],
            }
            connection.execute(
                "INSERT INTO publication_previews VALUES (?,?,?,?,?)",
                (
                    operation,
                    digest,
                    _bytes(intent).decode(),
                    _bytes(body).decode(),
                    body["receipt_id"],
                ),
            )
            return record(200, body)

    def write(self, publication_key: str, raw: bytes) -> tuple[int, dict[str, Any]]:
        try:
            request = _json(raw)
            if set(request) != {
                "intent",
                "preview_receipt_id",
                "preview_checksum",
                "approval_id",
                "approval_subject_digest",
                "content_base64",
            }:
                raise ValueError("write members differ")
            intent = request["intent"]
            operation, digest, target, expires = _intent(intent)
            if publication_key != intent["parameters"]["publication_key"]:
                raise ValueError("target differs")
            for name in ("preview_receipt_id", "approval_id"):
                _uuid(request[name])
            for name in ("preview_checksum", "approval_subject_digest"):
                _checksum(request[name])
            encoded = request["content_base64"]
            if not isinstance(encoded, str) or len(encoded) > 87384:
                raise ValueError("content limit")
            content = base64.b64decode(encoded, validate=True)
            if (
                base64.b64encode(content).decode() != encoded
                or len(content) != intent["size_bytes"]
                or hashlib.sha256(content).hexdigest() != intent["parameters"]["source"]["checksum"]
            ):
                raise ValueError("source bytes differ")
            write_digest = _sha(request)
        except (ValueError, KeyError, TypeError, binascii.Error, RecursionError):
            with self.source.connect() as connection:
                return self._record(
                    connection, "write", None, None, 400, {"error": "publication_request_invalid"}
                )
        with self.source.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")

            def record(status: int, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
                return self._record(connection, "write", operation, digest, status, body)

            if admission_fenced(connection):
                return record(423, {"error": "source_admission_fenced"})

            prior = connection.execute(
                "SELECT * FROM publication_receipts WHERE operation_id=?", (operation,)
            ).fetchone()
            if prior is not None:
                if (prior["intent_checksum"], prior["write_checksum"]) != (digest, write_digest):
                    return record(409, {"error": "publication_operation_conflict"})
                return record(200, self._receipt(connection, prior))
            preview = connection.execute(
                "SELECT * FROM publication_previews WHERE operation_id=?", (operation,)
            ).fetchone()
            if preview is None or (
                preview["intent_checksum"],
                preview["receipt_id"],
                _sha(json.loads(preview["body"])),
            ) != (digest, request["preview_receipt_id"], request["preview_checksum"]):
                return record(409, {"error": "publication_preview_mismatch"})
            if datetime.now(UTC) >= expires:
                return record(410, {"error": "publication_preview_expired"})
            current = self._current(connection, target)
            version = current["version"] if current is not None else 0
            if version != intent["parameters"]["expected_version"]:
                return record(409, {"error": "publication_target_changed"})
            body = {
                "profile": PROFILE,
                "service_version": VERSION,
                "operation_id": operation,
                "intent_checksum": digest,
                "write_checksum": write_digest,
                "preview_receipt_id": preview["receipt_id"],
                "preview_checksum": request["preview_checksum"],
                "approval_id": request["approval_id"],
                "approval_subject_digest": request["approval_subject_digest"],
                "receipt_id": str(uuid4()),
                "effect": "write",
                "publication_key": publication_key,
                "version": version + 1,
                "checksum": intent["parameters"]["source"]["checksum"],
                "media_type": intent["media_type"],
                "size_bytes": len(content),
                "committed_at": _now(),
            }
            connection.execute(
                "INSERT INTO publications VALUES (?,?,?,?,?,?)",
                (target, version + 1, operation, content, body["checksum"], intent["media_type"]),
            )
            connection.execute(
                "INSERT INTO publication_receipts VALUES (?,?,?,?,?)",
                (operation, digest, write_digest, _sha(body), _bytes(body).decode()),
            )
            return record(200, body)

    @staticmethod
    def _receipt(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        body = cast(dict[str, Any], json.loads(row["body"]))
        publication = connection.execute(
            "SELECT * FROM publications WHERE operation_id=?", (row["operation_id"],)
        ).fetchone()
        if (
            publication is None
            or _sha(body) != row["receipt_checksum"]
            or hashlib.sha256(publication["content"]).hexdigest() != body["checksum"]
            or len(publication["content"]) != body["size_bytes"]
            or (publication["checksum"], publication["media_type"], publication["version"])
            != (body["checksum"], body["media_type"], body["version"])
        ):
            raise sqlite3.IntegrityError("publication receipt or bytes invalid")
        return body

    def lookup(self, operation: str, digest: str) -> tuple[int, dict[str, Any]]:
        try:
            _uuid(operation)
            _checksum(digest)
        except ValueError:
            with self.source.connect() as connection:
                return self._record(
                    connection, "lookup", None, None, 400, {"error": "publication_request_invalid"}
                )
        with self.source.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if admission_fenced(connection):
                return self._record(
                    connection,
                    "lookup",
                    operation,
                    digest,
                    423,
                    {"error": "source_admission_fenced"},
                )
            row = connection.execute(
                "SELECT * FROM publication_receipts WHERE operation_id=?", (operation,)
            ).fetchone()
            prior = connection.execute(
                "SELECT intent_checksum FROM publication_previews WHERE operation_id=?",
                (operation,),
            ).fetchone()
            physical = connection.execute(
                "SELECT operation_id FROM publications WHERE operation_id=?", (operation,)
            ).fetchone()
            if row is None and physical is not None:
                raise sqlite3.IntegrityError("physical publication has no committed receipt")
            if prior is not None and prior["intent_checksum"] != digest:
                status, body = 409, {"error": "publication_operation_conflict"}
            elif row is None:
                status, body = (
                    404,
                    {
                        "profile": PROFILE,
                        "service_version": VERSION,
                        "operation_id": operation,
                        "intent_checksum": digest,
                        "state": "absent",
                    },
                )
            elif row["intent_checksum"] != digest:
                status, body = 409, {"error": "publication_operation_conflict"}
            else:
                status, body = 200, self._receipt(connection, row)
            return self._record(connection, "lookup", operation, digest, status, body)
