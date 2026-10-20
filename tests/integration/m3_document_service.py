"""Owned independent HTTP fixture, shared by transport and SQL handler tests."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import uuid4

import pytest

CONTENT = b"Synthetic independent HTTP document: cite its pinned version.\n"


SHA = hashlib.sha256(CONTENT).hexdigest()


@dataclass
class Service:
    server: ThreadingHTTPServer
    journal: list[dict[str, object]]
    mode: str = "valid"
    credential_seen: bool = False
    content: bytes | None = None
    document_key: str = "document.v1"
    media_type: str = "text/plain"

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"


@pytest.fixture
def service() -> Iterator[Service]:
    owner: Service

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            key = self.headers.get("X-GridCrew-Request-Key", "missing")
            owner.credential_seen = self.headers.get("Authorization") == "Bearer fixture-only"
            owner.journal.append({"method": self.command, "path": self.path, "request_key": key})
            content = CONTENT if owner.content is None else owner.content
            body: dict[str, Any] = {
                "request_key": key,
                "receipt_id": str(uuid4()),
                "service_version": "gridcrew.synthetic-document-service.v1",
                "document_key": owner.document_key,
                "document_version": 1,
                "checksum": hashlib.sha256(content).hexdigest(),
                "media_type": owner.media_type,
                "size_bytes": len(content),
                "content_base64": base64.b64encode(content).decode(),
                "data_time": datetime.now(UTC).isoformat(),
            }
            status, content_type, encoding = 200, "application/json", "identity"
            if owner.mode == "redirect":
                status = 302
            elif owner.mode == "http_failure":
                status = 503
            elif owner.mode == "timeout":
                time.sleep(1.2)
            elif owner.mode == "request_key":
                body["request_key"] = "different.request"
            elif owner.mode == "document_key":
                body["document_key"] = "another.document"
            elif owner.mode == "document_version":
                body["document_version"] = 2
            elif owner.mode == "checksum":
                body["checksum"] = "0" * 64
            elif owner.mode == "content_checksum":
                body["content_base64"] = base64.b64encode(b"x" * len(content)).decode()
            elif owner.mode == "size":
                body["size_bytes"] += 1
            elif owner.mode == "base64":
                body["content_base64"] = "####"
            elif owner.mode == "schema":
                body["document_version"] = True
            elif owner.mode == "content_type":
                content_type = "text/plain"
            elif owner.mode == "encoding":
                encoding = "gzip"
            raw = json.dumps(body).encode()
            if owner.mode == "oversize":
                raw = b"x" * 100000
            elif owner.mode == "duplicate_key":
                raw = b'{"receipt_id":null,"receipt_id":null}'
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Encoding", encoding)
            self.send_header("Content-Length", str(len(raw)))
            if status == 302:
                self.send_header("Location", owner.origin + "/must-not-follow")
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = False
    owner = Service(server, [])
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02))
    thread.start()
    try:
        yield owner
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        assert not thread.is_alive()
