"""Actual loopback health/source bytes; no model, Docker or original business IO."""

from __future__ import annotations

import asyncio
import copy
import json
import socket
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_observability.privacy_native_http import (
    NativeHTTPWindow,
    _check_native_response,
    install_native_http_window,
    replay_native_http,
)
from gridcrew_observability.worker_lifecycle import WorkerHealth, WorkerHealthServer
from gridcrew_testing.m3_documents import DocumentStore, make_server

ROOT = Path(__file__).resolve().parents[1]


class Report:
    def __init__(self) -> None:
        self.gaps: set[str] = set()
        self.members: list[tuple[str, dict[str, Any], bytes]] = []
        self.identities: list[dict[str, Any]] = []

    def identity(self, value: dict[str, Any]) -> None:
        self.identities.append(value)

    def member(self, face: str, identity: dict[str, Any], raw: bytes) -> None:
        self.members.append((face, identity, raw))


def window(profile: Any) -> tuple[NativeHTTPWindow, list[Any]]:
    rows: list[Any] = []

    def emit(kind: str, row: dict[str, Any], raw: bytes) -> None:
        rows.append((kind, copy.deepcopy(row), raw))

    observer = NativeHTTPWindow(
        emit,
        epoch=str(uuid4()),
        source_checksum="a" * 64,
        descriptor_checksum="b" * 64,
        profile=profile,
    )
    observer.open_window(str(uuid4()), "c" * 64, "d" * 64)
    return observer, rows


def replay(rows: list[Any]) -> Report:
    report = Report()
    replay_native_http(rows, report)
    return report


def request(port: int, raw: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
        client.sendall(raw)
        client.shutdown(socket.SHUT_WR)
        chunks = []
        while part := client.recv(65536):
            chunks.append(part)
        return b"".join(chunks)


@pytest.mark.asyncio
async def test_actual_worker_health_wire_and_fixed_contract() -> None:
    observer, rows = window("worker_health")
    health = WorkerHealth(phase="running")
    health.observe(True)
    with install_native_http_window(observer):
        server = WorkerHealthServer(health, 0)
    await server.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
        writer.write(b"GET /health/ready HTTP/1.1\r\nAuthorization: ignored-secret\r\n\r\n")
        await writer.drain()
        actual = await reader.read()
        writer.close()
        await writer.wait_closed()
    finally:
        await server.close()
    closing = observer.close_window()
    observer.inspect_window()
    report = replay(rows)
    assert not closing["gaps"] and not report.gaps
    assert [member[2] for member in report.members] == [actual]
    assert actual.startswith(b"HTTP/1.1 200 OK\r\n")
    assert b"ignored-secret" not in json.dumps(rows, default=str).encode()


@pytest.mark.parametrize("authorized,existing", [(True, True), (True, False), (False, True)])
def test_actual_source_wire_including_denied_bearer(
    tmp_path: Path, authorized: bool, existing: bool
) -> None:
    observer, rows = window("synthetic_documents")
    store = DocumentStore(tmp_path / "source", create=True)
    preparation = ROOT / "tests/fixtures/m3_parallel/synthetic_dataset.json"
    store.import_preparation(preparation)
    fixture = json.loads(preparation.read_bytes())["fixtures"][0]
    key, version = (fixture["fixture_key"], fixture["version"]) if existing else ("missing", 1)
    secret = uuid4().hex
    server = make_server(store, secret, observer=observer)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        token = secret if authorized else "wrong-native-token"
        actual = request(
            server.server_port,
            (
                f"GET /v1/documents/{key}/versions/{version} HTTP/1.0\r\n"
                f"Authorization: Bearer {token}\r\nX-GridCrew-Request-Key: native-case\r\n\r\n"
            ).encode(),
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
    assert not thread.is_alive()
    observer.close_window()
    report = replay(rows)
    assert not report.gaps
    assert [member[2] for member in report.members] == [actual]
    expected = b"200" if authorized and existing else b"404" if authorized else b"401"
    assert actual.startswith(b"HTTP/1.0 " + expected)
    assert secret not in json.dumps(rows, default=str)
    assert "wrong-native-token" not in json.dumps(rows, default=str)


@pytest.mark.parametrize(
    "raw",
    [
        b"DELETE /private-input HTTP/1.0\r\n\r\n",
        b"GET / HTTP/9.9\r\n\r\n",
    ],
)
def test_inherited_protocol_errors_are_captured_and_not_approved(
    tmp_path: Path, raw: bytes
) -> None:
    observer, rows = window("synthetic_documents")
    server = make_server(
        DocumentStore(tmp_path / "source", create=True), "fixture", observer=observer
    )
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        actual = request(server.server_port, raw)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
    observer.close_window()
    recorded = b"".join(body for kind, _row, body in rows if kind == "native_http_write")
    assert recorded == actual and actual
    assert replay(
        rows
    ).gaps  # HTML/protocol rejection is retained, never mistaken for JSON success.


@pytest.mark.parametrize("mutation", ["missing_chunk", "changed_wire", "auth", "late", "active"])
def test_replay_rejects_missing_tampered_or_unclosed_native_sources(mutation: str) -> None:
    observer, rows = window("worker_health")
    connection = observer.begin()
    body = b'{"status":"ok","phase":"running"}'
    wire = (
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
        + str(len(body)).encode()
        + b"\r\nConnection: close\r\n\r\n"
        + body
    )
    observer.write(connection, wire, True)
    observer.drained(connection)
    if mutation != "active":
        observer.end(connection)
    observer.close_window()
    if mutation != "active":
        assert not replay(rows).gaps
    if mutation == "late":
        late = observer.begin()
        observer.end(late)
        observer.inspect_window()
    if mutation == "missing_chunk":
        rows[:] = [row for row in rows if row[0] != "native_http_write"]
    if mutation == "changed_wire":
        index = next(i for i, row in enumerate(rows) if row[0] == "native_http_write")
        kind, meta, raw = rows[index]
        rows[index] = kind, meta, raw.replace(b"running", b"leaking")
    if mutation == "auth":
        for kind, meta, _ in rows:
            if kind == "native_http_end":
                meta["authentication"] = True
    assert replay(rows).gaps


def test_partial_write_and_observer_failure_never_issue_complete_source() -> None:
    observer, rows = window("worker_health")
    connection = observer.begin()
    observer.write(connection, b"partial", False)
    observer.end(connection, error="transport_failed")
    assert observer.close_window()["gaps"]
    assert replay(rows).gaps

    def fail(_kind: str, _row: Any, _raw: bytes) -> None:
        raise OSError("private sink detail")

    broken = NativeHTTPWindow(
        fail,
        epoch=str(uuid4()),
        source_checksum="a" * 64,
        descriptor_checksum="b" * 64,
        profile="worker_health",
    )
    with pytest.raises(ValueError, match="Durable"):
        broken.open_window(str(uuid4()), "c" * 64, "d" * 64)


@pytest.mark.parametrize(
    "profile,body,authentication,status",
    [
        ("worker_health", b'{"status":"ok","phase":"private","phase":"running"}', None, 200),
        ("worker_health", b'{"status":"ok","phase":NaN}', None, 200),
        ("synthetic_documents", b'{"error":"private-text"}', True, 500),
        ("synthetic_documents", b'{"error":"private-text"}', None, 500),
        ("synthetic_documents", b'{"error":"document_version_missing"}', True, 500),
    ],
)
def test_fixed_native_contract_does_not_hide_unrecognized_original_bytes(
    profile: str,
    body: bytes,
    authentication: bool | None,
    status: int,
) -> None:
    wire = (
        f"HTTP/1.0 {status} Test\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode() + body
    with pytest.raises(ValueError):
        _check_native_response(wire, profile, authentication)
