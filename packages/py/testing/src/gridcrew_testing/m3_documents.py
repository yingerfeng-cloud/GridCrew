"""Independent loopback source service for synthetic M3 acceptance documents.

Its SQLite stores only document bytes and HTTP receipts, never GridCrew tasks,
approvals, execution status or evaluation results. No model or customer I/O exists.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

from gridcrew_testing.m3_fences import ROUTE as FENCE_ROUTE
from gridcrew_testing.m3_fences import AdmissionFenceStore, admission_fenced
from gridcrew_testing.m3_journals import ROUTE as JOURNAL_ROUTE
from gridcrew_testing.m3_journals import JournalStore
from gridcrew_testing.m3_publications import (
    LOOKUP_ROUTE,
    PREVIEW_ROUTE,
    WRITE_ROUTE,
    PublicationStore,
)
from gridcrew_testing.m3_publications import PROFILE as PUBLICATION_PROFILE

VERSION = "gridcrew.synthetic-document-service.v1"
KEY = re.compile(r"[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*")
REQUEST_KEY = re.compile(r"[a-zA-Z0-9_.:-]{1,256}")
ROUTE = re.compile(r"/v1/documents/([a-z0-9._-]+)/versions/([1-9][0-9]{0,9})")
MAX_DOCUMENT_BYTES = 65536
APPLICATION_ID = 0x47524333


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate source JSON member")
        result[key] = value
    return result


class DocumentStore:
    def __init__(self, root: Path, *, create: bool = False) -> None:
        if create:
            root.mkdir(mode=0o700, parents=False, exist_ok=False)
        if root.is_symlink() or not root.is_dir() or root.stat().st_mode & 0o077:
            raise ValueError("source storage requires a private real directory")
        self.path = root / "documents.sqlite3"
        if self.path.is_symlink() or (self.path.exists() and self.path.stat().st_mode & 0o077):
            raise ValueError("source storage requires a private real database file")
        if not self.path.exists():
            if not create:
                raise ValueError("source database is missing")
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        with self.connect() as connection:
            if not create:
                if (
                    connection.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                    or connection.execute("PRAGMA user_version").fetchone()[0] != 1
                ):
                    raise ValueError("source database ownership or schema marker is missing")
                return
            connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
            connection.execute("PRAGMA user_version=1")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS documents (
                    document_key TEXT NOT NULL, version INTEGER NOT NULL,
                    media_type TEXT NOT NULL, content BLOB NOT NULL,
                    checksum TEXT NOT NULL, data_time TEXT NOT NULL,
                    PRIMARY KEY(document_key, version)
                );
                CREATE TABLE IF NOT EXISTS receipts (
                    request_key TEXT PRIMARY KEY, document_key TEXT NOT NULL,
                    version INTEGER NOT NULL, receipt_id TEXT NOT NULL UNIQUE,
                    body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS journal (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_key TEXT, document_key TEXT, version INTEGER,
                    status INTEGER NOT NULL, receipt_id TEXT, observed_at TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS document_no_update BEFORE UPDATE ON documents
                    BEGIN SELECT RAISE(ABORT, 'document version immutable'); END;
                CREATE TRIGGER IF NOT EXISTS document_no_delete BEFORE DELETE ON documents
                    BEGIN SELECT RAISE(ABORT, 'document version immutable'); END;
                CREATE TRIGGER IF NOT EXISTS receipt_no_update BEFORE UPDATE ON receipts
                    BEGIN SELECT RAISE(ABORT, 'receipt immutable'); END;
                CREATE TRIGGER IF NOT EXISTS receipt_no_delete BEFORE DELETE ON receipts
                    BEGIN SELECT RAISE(ABORT, 'receipt immutable'); END;
                CREATE TRIGGER IF NOT EXISTS journal_no_update BEFORE UPDATE ON journal
                    BEGIN SELECT RAISE(ABORT, 'journal append only'); END;
                CREATE TRIGGER IF NOT EXISTS journal_no_delete BEFORE DELETE ON journal
                    BEGIN SELECT RAISE(ABORT, 'journal append only'); END;
            """)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def import_preparation(self, source: Path) -> int:
        if source.stat().st_size > 2_000_000:
            raise ValueError("source preparation exceeds import limit")
        value = json.loads(source.read_bytes(), object_pairs_hook=_unique_pairs)
        if (
            not isinstance(value, dict)
            or value.get("status") != "software_preparation_not_frozen_not_run"
            or not isinstance(value.get("fixtures"), list)
        ):
            raise ValueError("expected unexecuted synthetic preparation sources")
        rows = []
        seen: set[tuple[str, int]] = set()
        registered_at = datetime.now(UTC).isoformat()
        for item in value["fixtures"]:
            if (
                not isinstance(item, dict)
                or item.get("provenance") != "local_synthetic_preparation"
            ):
                raise ValueError("only explicit synthetic preparation is admitted")
            key, version, media = (
                item.get("fixture_key"),
                item.get("version"),
                item.get("media_type"),
            )
            if (
                not isinstance(key, str)
                or len(key) > 128
                or KEY.fullmatch(key) is None
                or type(version) is not int
                or not 1 <= version <= 2147483647
                or media not in {"text/plain", "application/json"}
                or not isinstance(item.get("content_utf8"), str)
            ):
                raise ValueError("source identity or media type is invalid")
            content = item["content_utf8"].encode("utf-8")
            digest = hashlib.sha256(content).hexdigest()
            if (
                not 1 <= len(content) <= MAX_DOCUMENT_BYTES
                or type(item.get("byte_length")) is not int
                or len(content) != item.get("byte_length")
                or digest != item.get("checksum")
            ):
                raise ValueError("source bytes differ from their declared size or checksum")
            if (key, version) in seen:
                raise ValueError("duplicate document version in preparation")
            seen.add((key, version))
            rows.append((key, version, media, content, digest, registered_at))
        if not rows or len(rows) > 256:
            raise ValueError("source import requires 1 to 256 concrete document versions")
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for row in rows:
                existing = connection.execute(
                    "SELECT * FROM documents WHERE document_key=? AND version=?", row[:2]
                ).fetchone()
                if existing is not None:
                    if (existing["media_type"], existing["content"], existing["checksum"]) != row[
                        2:5
                    ]:
                        raise ValueError("existing immutable document version differs")
                    continue
                connection.execute("INSERT INTO documents VALUES (?,?,?,?,?,?)", row)
        return len(rows)

    def read(self, request_key: str, key: str, version: int) -> tuple[int, dict[str, Any]]:
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if admission_fenced(connection):
                connection.execute(
                    "INSERT INTO journal (request_key,document_key,version,status,observed_at) "
                    "VALUES (?,?,?,?,?)",
                    (request_key, key, version, 423, datetime.now(UTC).isoformat()),
                )
                return 423, {"error": "source_admission_fenced"}
            document = connection.execute(
                "SELECT * FROM documents WHERE document_key=? AND version=?", (key, version)
            ).fetchone()
            prior = connection.execute(
                "SELECT * FROM receipts WHERE request_key=?", (request_key,)
            ).fetchone()
            receipt_id = None
            body: dict[str, Any]
            if prior is not None and (prior["document_key"], prior["version"]) != (key, version):
                status, body = 409, {"error": "request_key_conflict"}
            elif document is None:
                status, body = 404, {"error": "document_version_missing"}
            elif (
                hashlib.sha256(document["content"]).hexdigest() != document["checksum"]
                or not 1 <= len(document["content"]) <= MAX_DOCUMENT_BYTES
            ):
                status, body = 500, {"error": "stored_document_invalid"}
            elif prior is not None:
                status, body = 200, json.loads(prior["body"])
                receipt_id = prior["receipt_id"]
            else:
                receipt_id = str(uuid4())
                status, body = (
                    200,
                    {
                        "request_key": request_key,
                        "receipt_id": receipt_id,
                        "service_version": VERSION,
                        "document_key": key,
                        "document_version": version,
                        "checksum": document["checksum"],
                        "media_type": document["media_type"],
                        "size_bytes": len(document["content"]),
                        "content_base64": base64.b64encode(document["content"]).decode(),
                        "data_time": document["data_time"],
                    },
                )
                connection.execute(
                    "INSERT INTO receipts VALUES (?,?,?,?,?)",
                    (request_key, key, version, receipt_id, json.dumps(body, ensure_ascii=False)),
                )
            connection.execute(
                "INSERT INTO journal (request_key, document_key, version, status, receipt_id, "
                "observed_at) VALUES (?,?,?,?,?,?)",
                (request_key, key, version, status, receipt_id, datetime.now(UTC).isoformat()),
            )
            return status, body

    def rejected(self, status: int) -> None:
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO journal (status, observed_at) VALUES (?,?)",
                (status, datetime.now(UTC).isoformat()),
            )

    def attempts(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [
                dict(row) for row in connection.execute("SELECT * FROM journal ORDER BY sequence")
            ]


def make_server(
    store: DocumentStore,
    credential: str,
    *,
    port: int = 0,
    publications: PublicationStore | None = None,
    journals: JournalStore | None = None,
    fences: AdmissionFenceStore | None = None,
    observer: Any = None,
) -> ThreadingHTTPServer:
    if (
        not credential
        or len(credential) > 8192
        or re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", credential) is None
    ):
        raise ValueError("source credential unavailable or invalid")
    if type(port) is not int or (port != 0 and not 1024 <= port <= 65535):
        raise ValueError("source service requires an unprivileged loopback port")
    if journals is not None and journals.source.path != store.path:
        raise ValueError("journal must describe this exact owned source database")
    if fences is not None and fences.journals is not journals:
        raise ValueError("Fence must describe this exact source instance and journal scope")

    if observer is not None and observer.binding["profile"] not in {
        "synthetic_documents",
        "synthetic_publication",
    }:
        raise ValueError("Actual synthetic source HTTP observer required")

    class Handler(BaseHTTPRequestHandler):
        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(5)

        def log_message(self, format: str, *args: object) -> None:
            pass

        def authenticated(self) -> bool:
            allowed = hmac.compare_digest(
                self.headers.get("Authorization", "").encode(), ("Bearer " + credential).encode()
            )
            if observer is not None:
                observer.authentication(getattr(self, "_native_http_connection", None), allowed)
            return allowed

        def do_GET(self) -> None:
            if not self.authenticated():
                store.rejected(401)
                self.reply(401, {"error": "source_authentication_required"})
                return
            if self.path == JOURNAL_ROUTE:
                if journals is None:
                    self.reply(404, {"error": "journal_snapshot_not_enabled"})
                    return
                values = self.headers.get_all("X-GridCrew-Journal-Request", [])
                try:
                    if len(values) != 1 or not 1 <= len(values[0]) <= 5480:
                        raise ValueError("journal header bound")
                    raw = base64.b64decode(values[0], validate=True)
                    body = journals.snapshot(raw)
                except (ValueError, binascii.Error):
                    self.reply(400, {"error": "journal_snapshot_invalid"})
                except (sqlite3.Error, OSError):
                    self.reply(500, {"error": "journal_snapshot_unavailable"})
                else:
                    self.reply(200, body)
                return
            if publications is not None:
                preview = PREVIEW_ROUTE.fullmatch(self.path)
                lookup = LOOKUP_ROUTE.fullmatch(self.path)
                if preview is not None or lookup is not None:
                    try:
                        if preview is not None:
                            values = self.headers.get_all("X-GridCrew-Publication-Intent", [])
                            status, body = publications.preview(
                                preview[1], values[0] if len(values) == 1 else ""
                            )
                        else:
                            assert lookup is not None
                            values = self.headers.get_all("X-GridCrew-Intent-Checksum", [])
                            status, body = publications.lookup(
                                lookup[1], values[0] if len(values) == 1 else ""
                            )
                    except (sqlite3.Error, ValueError):
                        self.reply(500, {"error": "publication_storage_unavailable"})
                        return
                    self.reply(status, body)
                    return
            match = ROUTE.fullmatch(self.path)
            request_key = self.headers.get("X-GridCrew-Request-Key", "")
            if (
                match is None
                or REQUEST_KEY.fullmatch(request_key) is None
                or int(match[2]) > 2147483647
            ):
                store.rejected(400)
                self.reply(400, {"error": "source_request_invalid"})
                return
            try:
                status, body = store.read(request_key, match[1], int(match[2]))
            except sqlite3.Error:
                self.reply(500, {"error": "source_storage_unavailable"})
                return
            self.reply(status, body)

        def do_POST(self) -> None:
            store.rejected(405)
            self.reply(405, {"error": "source_read_only"})

        def do_PUT(self) -> None:
            if self.path == FENCE_ROUTE:
                if fences is None:
                    self.reply(404, {"error": "source_fencing_not_enabled"})
                    return
                if not self.authenticated():
                    self.reply(401, {"error": "source_authentication_required"})
                    return
                lengths = self.headers.get_all("Content-Length", [])
                if (
                    len(lengths) != 1
                    or not lengths[0].isascii()
                    or not lengths[0].isdigit()
                    or not 1 <= int(lengths[0]) <= 4096
                    or self.headers.get("Content-Type") != "application/json"
                    or self.headers.get("Transfer-Encoding") is not None
                    or self.headers.get("Content-Encoding", "identity") != "identity"
                ):
                    self.reply(400, {"error": "source_fence_request_invalid"})
                    return
                try:
                    body = fences.seal(self.rfile.read(int(lengths[0])))
                except (ValueError, KeyError, TypeError):
                    self.reply(409, {"error": "source_fence_conflict"})
                except (sqlite3.Error, OSError, TimeoutError):
                    self.reply(500, {"error": "source_fence_unavailable"})
                else:
                    self.reply(200, body)
                return
            if publications is None:
                store.rejected(405)
                self.reply(405, {"error": "source_read_only"})
                return
            if not self.authenticated():
                store.rejected(401)
                self.reply(401, {"error": "source_authentication_required"})
                return
            route = WRITE_ROUTE.fullmatch(self.path)
            lengths = self.headers.get_all("Content-Length", [])
            if (
                route is None
                or len(lengths) != 1
                or not lengths[0].isascii()
                or not lengths[0].isdigit()
                or not 1 <= int(lengths[0]) <= 131072
                or self.headers.get("Transfer-Encoding") is not None
                or self.headers.get("Content-Encoding", "identity") != "identity"
                or self.headers.get("Content-Type") != "application/json"
            ):
                store.rejected(400)
                self.reply(400, {"error": "publication_request_invalid"})
                return
            try:
                raw = self.rfile.read(int(lengths[0]))
                status, body = publications.write(route[1], raw)
            except (sqlite3.Error, ValueError, TimeoutError):
                self.reply(500, {"error": "publication_storage_unavailable"})
                return
            self.reply(status, body)

        def reply(self, status: int, body: dict[str, Any]) -> None:
            if body.get("profile") == PUBLICATION_PROFILE:
                raw = json.dumps(
                    body, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ).encode()
            else:
                # Preserve existing read wire bytes, including previously stored receipts.
                raw = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Encoding", "identity")
            self.send_header("Content-Length", str(len(raw)))
            if status == 200 and "checksum" in body:
                self.send_header("ETag", '"' + str(body["checksum"]) + '"')
            self.end_headers()
            self.wfile.write(raw)

    handler = observer.observe_handler(Handler) if observer is not None else Handler
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = False
    return server


@contextmanager
def running_server(
    store: DocumentStore,
    credential: str,
    *,
    publications: PublicationStore | None = None,
    journals: JournalStore | None = None,
    fences: AdmissionFenceStore | None = None,
) -> Iterator[ThreadingHTTPServer]:
    server = make_server(
        store, credential, publications=publications, journals=journals, fences=fences
    )
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        if thread.is_alive():
            raise RuntimeError("source server did not stop")


def main() -> None:
    parser = argparse.ArgumentParser(description="Owned synthetic document source service")
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--create-from", type=Path)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--enable-publications", action="store_true")
    parser.add_argument("--journal-scope", type=Path)
    parser.add_argument("--exclusive-journal-owner")
    args = parser.parse_args()
    store = DocumentStore(args.store, create=args.create_from is not None)
    if args.create_from is not None:
        store.import_preparation(args.create_from)
    credential = os.environ.get("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN", "")
    journals = None
    if args.journal_scope is not None:
        if not 1 <= args.journal_scope.stat().st_size <= 2048:
            raise ValueError("journal scope file exceeds its bound")
        scope = json.loads(args.journal_scope.read_bytes(), object_pairs_hook=_unique_pairs)
        journals = JournalStore(store, scope, exclusive_owner=args.exclusive_journal_owner)
    publications = PublicationStore(store) if args.enable_publications else None
    if args.exclusive_journal_owner is not None and journals is None:
        raise ValueError("Exclusive source admission requires an explicit journal scope")
    fences = (
        AdmissionFenceStore(journals, args.exclusive_journal_owner)
        if journals is not None and args.exclusive_journal_owner is not None
        else None
    )
    server = make_server(
        store,
        credential,
        port=args.port,
        publications=publications,
        journals=journals,
        fences=fences,
    )
    print(
        json.dumps(
            {
                "status": "ready",
                "host": "127.0.0.1",
                "port": server.server_port,
                "service_version": VERSION,
            }
        ),
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.1)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
