"""Opt-in native HTTP outlet originals, without request headers or an ASGI surrogate.

Only an owned server installs the observer. Successful write/drain records describe
the local transport boundary, never confirmed client delivery or GridCrew IAM.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Literal
from uuid import UUID, uuid4

Profile = Literal["worker_health", "synthetic_documents", "synthetic_publication"]
Sink = Callable[[str, dict[str, Any], bytes], None]
MAX_CONNECTIONS = 8192
MAX_CONNECTION_BYTES = 8 * 1024 * 1024
MAX_WINDOW_BYTES = 128 * 1024 * 1024
SOURCE_REJECTIONS = {
    (400, "publication_request_invalid"),
    (400, "source_request_invalid"),
    (400, "journal_snapshot_invalid"),
    (400, "source_fence_request_invalid"),
    (401, "source_authentication_required"),
    (404, "document_version_missing"),
    (404, "journal_snapshot_not_enabled"),
    (404, "source_fencing_not_enabled"),
    (405, "source_read_only"),
    (409, "request_key_conflict"),
    (409, "source_fence_conflict"),
    (409, "publication_operation_conflict"),
    (409, "publication_target_changed"),
    (409, "publication_preview_mismatch"),
    (410, "publication_preview_expired"),
    (423, "source_admission_fenced"),
    (500, "stored_document_invalid"),
    (500, "source_storage_unavailable"),
    (500, "publication_storage_unavailable"),
    (500, "journal_snapshot_unavailable"),
    (500, "source_fence_unavailable"),
}


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate native HTTP JSON member")
        result[key] = value
    return result


def _nonfinite(_value: str) -> None:
    raise ValueError("Nonfinite native HTTP JSON value")


def _checksum(value: str) -> None:
    if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("Exact native HTTP source/descriptor/plan/scope checksum required")


class NativeHTTPWindow:
    def __init__(
        self,
        sink: Sink,
        *,
        epoch: str,
        source_checksum: str,
        descriptor_checksum: str,
        profile: Profile,
    ) -> None:
        if str(UUID(epoch)) != epoch or not UUID(epoch).int:
            raise ValueError("Actual process epoch required")
        _checksum(source_checksum)
        _checksum(descriptor_checksum)
        if profile not in {"worker_health", "synthetic_documents", "synthetic_publication"}:
            raise ValueError("Fixed native server profile required")
        self.sink = sink
        self.binding = dict(
            epoch=epoch,
            instance=str(uuid4()),
            source_checksum=source_checksum,
            descriptor_checksum=descriptor_checksum,
            profile=profile,
        )
        self.lock = threading.RLock()
        self.window: dict[str, Any] | None = None
        self.closed: dict[str, Any] | None = None
        self.active: dict[str, dict[str, Any]] = {}
        self.connections: list[dict[str, Any]] = []
        self.sequence = self.total_bytes = 0
        self.gaps: set[str] = set()

    def _emit(self, kind: str, row: dict[str, Any], raw: bytes = b"") -> None:
        try:
            self.sink("native_http_" + kind, {**self.binding, **row}, raw)
        except Exception:
            self.gaps.add("native_http_sink_failed")

    def open_window(self, run_id: str, plan_checksum: str, scope_checksum: str) -> dict[str, Any]:
        with self.lock:
            if self.window is not None or self.closed is not None or self.active:
                raise ValueError("One fresh quiescent native HTTP window required")
            if str(UUID(run_id)) != run_id or not UUID(run_id).int:
                raise ValueError("Actual Run required")
            _checksum(plan_checksum)
            _checksum(scope_checksum)
            self.window = dict(
                run_id=run_id, plan_checksum=plan_checksum, scope_checksum=scope_checksum
            )
            self._emit("opening", self.window)
            if self.gaps:
                raise ValueError("Durable native HTTP opening required")
            return {**self.binding, **self.window}

    def begin(self) -> str | None:
        with self.lock:
            if self.window is None and self.closed is None:
                return None  # Explicit bootstrap, without a business proof identity.
            self.sequence += 1
            connection = str(uuid4())
            window = self.window or self.closed or {}
            row = dict(
                **{key: window[key] for key in ("run_id", "plan_checksum", "scope_checksum")},
                connection_id=connection,
                sequence=self.sequence,
                writes=0,
                bytes=0,
                accepted_bytes=0,
                transport_drained=False,
                authentication=None,
                gaps=[],
            )
            if self.window is None:
                row["gaps"].append("native_http_after_closing")
                self.gaps.add("native_http_after_closing")
            if len(self.connections) + len(self.active) >= MAX_CONNECTIONS:
                row["gaps"].append("native_http_connection_bound")
                self.gaps.add("native_http_connection_bound")
            self.active[connection] = row
            self._emit("start", {k: v for k, v in row.items() if k != "gaps"})
            return connection

    def authentication(self, connection: str | None, allowed: bool) -> None:
        """Observe the existing service comparison result; never substitute IAM."""
        if connection is None:
            return
        with self.lock:
            row = self.active[connection]
            if row["authentication"] is not None:
                row["gaps"].append("native_http_duplicate_authentication")
            row["authentication"] = allowed
            self._emit("authentication", dict(connection_id=connection, allowed=allowed))

    def write(self, connection: str | None, raw: bytes, accepted: bool) -> None:
        if connection is None:
            return
        with self.lock:
            row = self.active[connection]
            row["writes"] += 1
            start = row["bytes"]
            row["bytes"] += len(raw)
            self.total_bytes += len(raw)
            within = row["bytes"] <= MAX_CONNECTION_BYTES and self.total_bytes <= MAX_WINDOW_BYTES
            if not within:
                row["gaps"].append("native_http_capture_bound")
            if accepted:
                row["accepted_bytes"] += len(raw)
            else:
                row["gaps"].append("native_http_write_outcome_unknown")
            self._emit(
                "write",
                dict(
                    connection_id=connection,
                    sequence=row["writes"],
                    offset=start,
                    bytes=len(raw),
                    sha256=_sha(raw),
                    accepted=accepted,
                    archived=within,
                ),
                raw if within else b"",
            )

    def drained(self, connection: str | None) -> None:
        if connection is not None:
            with self.lock:
                self.active[connection]["transport_drained"] = True

    def end(self, connection: str | None, *, error: str | None = None) -> None:
        if connection is None:
            return
        with self.lock:
            row = self.active.pop(connection)
            if error is not None:
                # No original exception message, request line or credentials.
                row["gaps"].append("native_http_handler_failed")
            if not row["transport_drained"] and row["bytes"]:
                row["gaps"].append("native_http_transport_not_drained")
            self.gaps.update(row["gaps"])
            if len(self.connections) < MAX_CONNECTIONS:
                self.connections.append(row)
            self._emit("end", row)

    def close_window(self) -> dict[str, Any]:
        with self.lock:
            if self.window is None:
                raise ValueError("Actual native HTTP opening required")
            if self.active:
                self.gaps.add("native_http_connections_still_active")
            row = dict(
                **self.window,
                closing_sequence=self.sequence,
                wire_bytes=self.total_bytes,
                active_connection_ids=sorted(self.active),
                connections=list(self.connections),
                gaps=sorted(self.gaps),
            )
            self._emit("closing", row)
            self.window, self.closed = None, row
            return {**self.binding, **row}

    def inspect_window(self) -> dict[str, Any]:
        with self.lock:
            if self.closed is None or self.window is not None:
                raise ValueError("Closed native HTTP window required")
            row = dict(
                run_id=self.closed["run_id"],
                observed_sequence=self.sequence,
                closing_sequence=self.closed["closing_sequence"],
                active_connection_ids=sorted(self.active),
                gaps=sorted(self.gaps),
            )
            self._emit("inspection", row)
            return {**self.binding, **row}

    def observe_handler(self, handler: type[Any]) -> type[Any]:
        """Preserve the actual handler, including inherited send_error/finish paths."""
        return type(
            "Observed" + handler.__name__,
            (ObservedHTTPRequestHandler, handler),
            {"native_http_observer": self, "__module__": handler.__module__},
        )


_installed: ContextVar[NativeHTTPWindow | None] = ContextVar("native_http_window", default=None)


@contextmanager
def install_native_http_window(value: NativeHTTPWindow) -> Iterator[None]:
    if type(value) is not NativeHTTPWindow or _installed.get() is not None:
        raise ValueError("One explicit server-owned native HTTP observer required")
    token = _installed.set(value)
    try:
        yield
    finally:
        _installed.reset(token)


def current_native_http_window() -> NativeHTTPWindow | None:
    return _installed.get()


class _ObservedWriter:
    def __init__(self, original: Any, observer: NativeHTTPWindow, connection: str | None) -> None:
        self.original, self.observer, self.connection = original, observer, connection

    def __getattr__(self, name: str) -> Any:
        return getattr(self.original, name)

    def write(self, value: Any) -> Any:
        raw = bytes(value)
        try:
            result = self.original.write(value)
        except BaseException:
            self.observer.write(self.connection, raw, False)
            raise
        self.observer.write(self.connection, raw, result is None or result == len(raw))
        return result


class ObservedHTTPRequestHandler:
    """Mixin before the actual stdlib handler, including inherited protocol errors."""

    native_http_observer: NativeHTTPWindow | None = None
    wfile: Any

    def setup(self) -> None:
        observer = self.native_http_observer
        self._native_http_connection = observer.begin() if observer is not None else None
        self._native_http_error: str | None = None
        try:
            super().setup()  # type: ignore[misc]
            if observer is not None:
                self.wfile = _ObservedWriter(self.wfile, observer, self._native_http_connection)
        except BaseException:
            if observer is not None:
                observer.end(self._native_http_connection, error="setup_failed")
                self._native_http_connection = None
            raise

    def handle(self) -> None:
        try:
            super().handle()  # type: ignore[misc]
        except BaseException:
            self._native_http_error = "handle_failed"
            raise

    def finish(self) -> None:
        observer = self.native_http_observer
        try:
            super().finish()  # type: ignore[misc]
        except BaseException:
            self._native_http_error = "finish_failed"
            raise
        finally:
            if observer is not None:
                if self._native_http_error is None:
                    observer.drained(self._native_http_connection)
                observer.end(self._native_http_connection, error=self._native_http_error)

    def observe_native_authentication(self, allowed: bool) -> bool:
        if self.native_http_observer is not None:
            self.native_http_observer.authentication(self._native_http_connection, allowed)
        return allowed


def replay_native_http(records: Any, report: Any) -> None:
    """Replay exact wire inventories; source bearer checks never become platform IAM.

    The protected sealed host supplies producer provenance and the complete ledger.
    Gateway operation/journal readers independently check business authorization.
    """
    groups: dict[tuple[str, str], list[Any]] = {}
    known = {"opening", "start", "authentication", "write", "end", "closing", "inspection"}
    for kind, row, raw in records:
        if not kind.startswith("native_http_"):
            continue
        if kind.removeprefix("native_http_") not in known:
            report.gaps.add("native_http_unknown_original")
        key = row.get("epoch"), row.get("instance")
        if not all(isinstance(value, str) and value for value in key):
            report.gaps.add("native_http_identity_unavailable")
            continue
        groups.setdefault(key, []).append((kind, row, raw))
    for events in groups.values():
        try:
            openings = [row for kind, row, _ in events if kind == "native_http_opening"]
            closings = [row for kind, row, _ in events if kind == "native_http_closing"]
            if len(openings) != 1 or len(closings) != 1:
                raise ValueError("opening_closing")
            opening, closing = openings[0], closings[0]
            binding = {
                key: opening[key]
                for key in (
                    "epoch",
                    "instance",
                    "source_checksum",
                    "descriptor_checksum",
                    "profile",
                )
            }
            identity = {
                **binding,
                **{key: opening[key] for key in ("run_id", "plan_checksum", "scope_checksum")},
                "family": "native_http",
            }
            report.identity(identity)
            for _kind, row, _raw in events:
                if any(row.get(key) != value for key, value in binding.items()):
                    raise ValueError("binding")
            if any(closing.get(key) != value for key, value in opening.items()):
                raise ValueError("window")
            if closing["gaps"] or closing["active_connection_ids"]:
                raise ValueError("closing_gap")
            starts = [row for kind, row, _ in events if kind == "native_http_start"]
            ends = [row for kind, row, _ in events if kind == "native_http_end"]
            ids = [row["connection_id"] for row in starts]
            if (
                len(ids) != len(set(ids))
                or [row["sequence"] for row in starts] != list(range(1, len(starts) + 1))
                or closing["closing_sequence"] != len(starts)
                or len(ends) != len(starts)
                or {row["connection_id"] for row in ends} != set(ids)
                or closing["connections"]
                != [
                    {key: value for key, value in row.items() if key not in binding} for row in ends
                ]
            ):
                raise ValueError("connection_inventory")
            for kind, row, _raw in events:
                if kind in {"native_http_authentication", "native_http_write", "native_http_end"}:
                    if row.get("connection_id") not in ids:
                        raise ValueError("orphan_original")
                if kind == "native_http_inspection" and (
                    row["gaps"]
                    or row["active_connection_ids"]
                    or row["observed_sequence"] != len(starts)
                    or row["closing_sequence"] != len(starts)
                ):
                    raise ValueError("late_original")
            total = 0
            for start in starts:
                connection = start["connection_id"]
                if any(
                    start.get(key) != opening[key]
                    for key in ("run_id", "plan_checksum", "scope_checksum")
                ):
                    raise ValueError("connection_window")
                end = next(row for row in ends if row["connection_id"] == connection)
                if end["gaps"]:
                    raise ValueError("connection_gap")
                writes = [
                    (row, raw)
                    for kind, row, raw in events
                    if kind == "native_http_write" and row["connection_id"] == connection
                ]
                offset, chunks = 0, []
                for sequence, (row, raw) in enumerate(writes, 1):
                    if (
                        row["sequence"] != sequence
                        or row["offset"] != offset
                        or row["bytes"] != len(raw)
                        or row["sha256"] != _sha(raw)
                        or row["accepted"] is not True
                        or row["archived"] is not True
                    ):
                        raise ValueError("write_original")
                    offset += len(raw)
                    chunks.append(raw)
                if (
                    offset != end["bytes"]
                    or offset != end["accepted_bytes"]
                    or len(writes) != end["writes"]
                    or not end["transport_drained"]
                ):
                    raise ValueError("write_inventory")
                wire = b"".join(chunks)
                authentication = [
                    row["allowed"]
                    for kind, row, _ in events
                    if kind == "native_http_authentication" and row["connection_id"] == connection
                ]
                if authentication != (
                    [] if end["authentication"] is None else [end["authentication"]]
                ):
                    raise ValueError("authentication_original")
                if wire:
                    _check_native_response(wire, opening["profile"], end["authentication"])
                elif end["authentication"] is not None:
                    raise ValueError("native source authenticated request without response")
                report.member(
                    "read_exports",
                    {**identity, "connection_id": connection, "kind": "native_response_wire"},
                    wire,
                )
                total += offset
            if total != closing["wire_bytes"]:
                raise ValueError("window_byte_inventory")
        except (KeyError, TypeError, ValueError, UnicodeError, RecursionError):
            report.gaps.add("native_http_original_incomplete_or_unrecognized")


def _check_native_response(wire: bytes, profile: str, authentication: bool | None) -> None:
    head, separator, body = wire.partition(b"\r\n\r\n")
    if not separator or len(head) > 65536:
        raise ValueError("native HTTP response framing")
    lines = head.split(b"\r\n")
    status_line = lines.pop(0).split(b" ", 2)
    if len(status_line) < 2 or status_line[0] not in {b"HTTP/1.0", b"HTTP/1.1"}:
        raise ValueError("native HTTP status line")
    status = int(status_line[1])
    headers: dict[bytes, bytes] = {}
    for line in lines:
        name, sep, value = line.partition(b":")
        name = name.lower()
        if not sep or name in headers or name in {b"set-cookie", b"location", b"authorization"}:
            raise ValueError("native HTTP duplicate/credential header")
        headers[name] = value.strip()
    if (
        b"transfer-encoding" in headers
        or int(headers[b"content-length"]) != len(body)
        or headers[b"content-type"].split(b";", 1)[0] != b"application/json"
    ):
        raise ValueError("native HTTP body framing")
    value = json.loads(body, object_pairs_hook=_unique_pairs, parse_constant=_nonfinite)
    if not isinstance(value, dict):
        raise ValueError("native HTTP object body")
    if profile == "worker_health":
        if (
            authentication is not None
            or status_line
            != [
                b"HTTP/1.1",
                str(status).encode(),
                {200: b"OK", 404: b"Not Found", 503: b"Service Unavailable"}.get(status),
            ]
            or headers
            != {
                b"content-type": b"application/json",
                b"content-length": str(len(body)).encode(),
                b"connection": b"close",
            }
            or set(value) != {"status", "phase"}
            or status not in {200, 404, 503}
            or value["status"] != ("ok" if status == 200 else "unavailable")
            or value["phase"] not in {"starting", "running", "draining", "failed", "stopped"}
        ):
            raise ValueError("native health fixed infrastructure contract")
    elif profile in {"synthetic_documents", "synthetic_publication"}:
        if set(headers) - {
            b"server",
            b"date",
            b"content-type",
            b"content-encoding",
            b"content-length",
            b"etag",
            b"connection",
        }:
            raise ValueError("native source unrecognized response header")
        if 200 <= status < 300:
            if authentication is not True:
                raise ValueError("native source success without actual bearer comparison")
        elif (
            set(value) != {"error"}
            or not isinstance(value["error"], str)
            or (status, value["error"]) not in SOURCE_REJECTIONS
        ):
            raise ValueError("native source fixed rejection contract")
        elif authentication is False and (
            status != 401 or value["error"] != "source_authentication_required"
        ):
            raise ValueError("native source rejected bearer released other content")
    else:
        raise ValueError("native HTTP unknown source profile")
