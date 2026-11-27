"""Private process/output producer candidate. Import performs no operating-system I/O.

Only the explicit capture owner may start this library or request Run barriers.
It never launches business code or claims process exit/privacy qualification.
The host supplies a durable, bounded, nonlogging sink and trusted startup binding.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import PurePath
from typing import Any
from uuid import UUID, uuid4

Sink = Callable[[str, dict[str, Any], bytes], None]
MAX_CHUNK_BYTES = 65536
MAX_STREAM_BYTES = 64 * 1024 * 1024
MAX_STREAM_CHUNKS = 8192
STREAMS = {"stdout": 1, "stderr": 2}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _checksum(value: str) -> None:
    if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("exact source/descriptor/plan/scope checksum required")


@dataclass(frozen=True)
class StartupBinding:
    role: str
    source_directory: str
    source_checksum: str
    descriptor_checksum: str

    def __post_init__(self) -> None:
        if self.role not in {"api", "dispatcher", "agent", "tool", "artifact", "source"}:
            raise ValueError("fixed process role required")
        if not PurePath(self.source_directory).is_absolute():
            raise ValueError("startup-bound absolute source directory required")
        _checksum(self.source_checksum)
        _checksum(self.descriptor_checksum)


def native_process_identity(pid: int) -> bytes:
    """Read the exact native row for a single PID from the fixed ps command."""
    if type(pid) is not int or pid < 1:
        raise ValueError("positive process PID required")
    # gRPC's child fork hooks can write to stderr before exec. Redirect ps's own
    # diagnostics into its result only after exec preparation, retaining every
    # ps error while keeping unrelated pre-exec diagnostics out of the record.
    command = [
        "/bin/sh",
        "-c",
        'exec "$@" 2>&1',
        "gridcrew-ps",
        "/bin/ps",
        "-p",
        str(pid),
        "-o",
        "uid=",
        "-o",
        "ppid=",
        "-o",
        "lstart=",
        "-o",
        "command=",
    ]
    observed = subprocess.run(  # noqa: S603 -- fixed command and positive integer PID
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=2,
        env={"LANG": "C", "LC_ALL": "C"},
        stdin=subprocess.DEVNULL,
    )
    raw = observed.stdout
    if (
        observed.returncode
        or not 1 <= len(raw) <= 16384
        or raw.count(b"\n") != 1
        or not raw.endswith(b"\n")
    ):
        raise ValueError("expected one complete native process identity row")
    return raw


def probe_self() -> dict[str, Any]:
    """Record this process's original arguments and native identity."""
    pid, uid, ppid = os.getpid(), os.getuid(), os.getppid()
    argv = tuple(sys.orig_argv)
    if len(argv) > 128 or sum(len(v.encode()) for v in argv) > 16384:
        raise ValueError("bounded original process arguments required")
    raw = native_process_identity(pid)
    parts = raw.decode().strip().split(None, 7)
    if len(parts) != 8 or (int(parts[0]), int(parts[1])) != (uid, ppid):
        raise ValueError("native ps and self identity differ")
    return {
        "pid": pid,
        "uid": uid,
        "ppid": ppid,
        "orig_argv": list(argv),
        "native_started": " ".join(parts[2:7]),
        "native_command": parts[7],
        "ps_stdout_hex": raw.hex(),
        "ps_sha256": _hash(raw),
        "observed_at": _now(),
    }


class NativeFDs:
    """Default OS ports; constructed without calling any of them."""

    pipe = staticmethod(os.pipe)
    dup = staticmethod(os.dup)
    close = staticmethod(os.close)
    read = staticmethod(os.read)
    write = staticmethod(os.write)

    @staticmethod
    def redirect(source: int, destination: int) -> None:
        os.dup2(source, destination, inheritable=True)

    @staticmethod
    def pipe_bound(fd: int) -> int:
        return int(os.fpathconf(fd, "PC_PIPE_BUF"))

    @staticmethod
    def flush() -> None:
        sys.stdout.flush()
        sys.stderr.flush()


@dataclass
class _Stream:
    name: str
    fd: int
    reader: int
    writer: int
    original: int
    read_bytes: int = 0
    archived_bytes: int = 0
    discarded_bytes: int = 0
    chunks: list[dict[str, Any]] = field(default_factory=list)
    body_chunks: list[dict[str, Any]] = field(default_factory=list)
    body_bytes: int = 0
    eof_at: str | None = None
    pending: bool = False
    tail: bytes = b""
    marker: bytes | None = None
    marker_ack: dict[str, Any] | None = None
    ack: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None


class ProcessOutputCapture:
    def __init__(
        self,
        binding: StartupBinding,
        sink: Sink,
        *,
        enabled: bool = False,
        fds: Any = None,
        identity_probe: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        if enabled is not True:
            raise ValueError("Process output capture is disabled")
        self.binding, self.sink = binding, sink
        self.fds = NativeFDs() if fds is None else fds
        self.probe = probe_self if identity_probe is None else identity_probe
        self.epoch = str(uuid4())
        self.guard, self.sink_guard, self.control = (
            threading.RLock(),
            threading.Lock(),
            threading.Lock(),
        )
        self.identity: dict[str, Any] | None = None
        self.streams: dict[str, _Stream] = {}
        self.gaps: set[str] = set()
        self.active = self.stopped = False
        self.window: dict[str, Any] | None = None
        self.runs: set[str] = set()
        self.writers: list[threading.Thread] = []
        self.used_markers: set[str] = set()

    def _emit(
        self, kind: str, metadata: dict[str, Any], raw: bytes = b"", *, strict: bool = False
    ) -> bool:
        try:
            with self.sink_guard:
                self.sink(kind, {"epoch": self.epoch, **metadata}, raw)
            return True
        except Exception:
            with self.guard:
                self.gaps.add("sink_failed")
            if strict:
                raise
            return False

    def start(self) -> dict[str, Any]:
        with self.control:
            if self.active or self.stopped or self.identity is not None:
                raise ValueError("fresh process capture required")
            self.identity = self.probe()
            if (
                any(
                    type(self.identity.get(k)) is not int or self.identity[k] <= 0
                    for k in ("pid", "ppid")
                )
                or type(self.identity.get("uid")) is not int
            ):
                raise ValueError("exact self native identity required")
            self._emit(
                "process_opening",
                {"identity": self.identity, "binding": vars(self.binding), "at": _now()},
                strict=True,
            )
            try:
                self.fds.flush()
            except Exception:
                self.gaps.add("capture_start_flush_failed")
                raise
            try:
                for name, fd in STREAMS.items():
                    original = self.fds.dup(fd)
                    try:
                        reader, writer = self.fds.pipe()
                    except BaseException:
                        self.fds.close(original)
                        raise
                    if min(original, reader, writer) <= 2:
                        raise ValueError("owned nonstandard capture descriptors required")
                    stream = _Stream(name, fd, reader, writer, original)
                    self.streams[name] = stream
                    stream.thread = threading.Thread(
                        target=self._drain, args=(stream,), daemon=True
                    )
                    stream.thread.start()
                    self.fds.redirect(writer, fd)
                    self.fds.close(writer)
                    stream.writer = -1
                self.active = True
                return self.checkpoint()
            except BaseException:
                self.gaps.add("capture_start_failed")
                self._restore()
                raise

    def _drain(self, stream: _Stream) -> None:
        try:
            while True:
                raw = self.fds.read(stream.reader, MAX_CHUNK_BYTES)
                if raw == b"":
                    with self.guard:
                        stream.eof_at = _now()
                    self._emit(
                        "stream_eof",
                        {
                            "stream": stream.name,
                            "fd": stream.fd,
                            "offset": stream.read_bytes,
                            "at": stream.eof_at,
                        },
                    )
                    return
                with self.guard:
                    start = stream.read_bytes
                    stream.read_bytes += len(raw)
                    row = {
                        "stream": stream.name,
                        "fd": stream.fd,
                        "sequence": len(stream.chunks) + 1,
                        "start_offset": start,
                        "end_offset": stream.read_bytes,
                        "bytes": len(raw),
                        "sha256": _hash(raw),
                        "read_at": _now(),
                    }
                    keep = (
                        not stream.discarded_bytes
                        and len(raw) <= MAX_CHUNK_BYTES
                        and stream.read_bytes <= MAX_STREAM_BYTES
                        and len(stream.chunks) < MAX_STREAM_CHUNKS
                    )
                    stream.pending = True
                    if not keep:
                        self.gaps.add("stream_bound_reached")
                accepted = keep and self._emit("output_chunk", row, raw)
                with self.guard:
                    stream.pending = False
                    if not accepted:
                        stream.discarded_bytes += len(raw)
                        continue
                    stream.archived_bytes += len(raw)
                    stream.chunks.append(row)
                    marker = stream.marker
                    if marker is not None:
                        combined = stream.tail + raw
                        at = combined.find(marker)
                        if at >= 0:
                            offset = start - len(stream.tail) + at
                            ack = {
                                "stream": stream.name,
                                "fd": stream.fd,
                                "marker_sha256": _hash(marker),
                                "marker_bytes": len(marker),
                                "marker_start_offset": offset,
                                "after_marker_offset": offset + len(marker),
                                "at": _now(),
                            }
                            if self._emit("barrier_ack", ack):
                                stream.marker_ack = ack
                                stream.marker = None
                                stream.ack.set()
                        stream.tail = combined[-(len(marker) - 1) :]
                    if self.window is not None and stream.marker_ack is not None:
                        body_start = stream.marker_ack["after_marker_offset"]
                        segment_start = max(start, body_start)
                        if segment_start < stream.read_bytes:
                            segment = raw[segment_start - start :]
                            body_row = {
                                "run_id": self.window["run_id"],
                                "plan_checksum": self.window["plan_checksum"],
                                "scope_checksum": self.window["scope_checksum"],
                                "stream": stream.name,
                                "fd": stream.fd,
                                "sequence": len(stream.body_chunks) + 1,
                                "source_start_offset": segment_start,
                                "source_end_offset": stream.read_bytes,
                                "start_offset": segment_start - body_start,
                                "end_offset": stream.read_bytes - body_start,
                                "bytes": len(segment),
                                "sha256": _hash(segment),
                                "source_chunk_sha256": row["sha256"],
                            }
                            if self._emit("run_body_chunk", body_row, segment):
                                stream.body_chunks.append(body_row)
                                stream.body_bytes += len(segment)
                            else:
                                self.gaps.add("run_body_archive_failed")
        except Exception:
            with self.guard:
                self.gaps.add("stream_read_failed")
        finally:
            try:
                self.fds.close(stream.reader)
            except OSError:
                with self.guard:
                    self.gaps.add("reader_close_failed")

    def checkpoint(self) -> dict[str, Any]:
        with self.guard:
            return {
                name: {
                    "read_offset": s.read_bytes,
                    "archived_offset": s.archived_bytes,
                    "discarded_bytes": s.discarded_bytes,
                    "pending_sink": s.pending,
                    "chunks": len(s.chunks),
                    "body_archived_bytes": s.body_bytes,
                    "eof_at": s.eof_at,
                }
                for name, s in self.streams.items()
            }

    def _write_marker(self, stream: _Stream, marker: bytes) -> None:
        try:
            if self.fds.write(stream.fd, marker) != len(marker):
                with self.guard:
                    self.gaps.add("partial_barrier_write")
        except Exception:
            with self.guard:
                self.gaps.add("barrier_write_failed")

    def open_window(
        self, run_id: str, plan_checksum: str, scope_checksum: str, *, timeout: float = 3
    ) -> dict[str, Any]:
        with self.control:
            if not self.active or self.window is not None or run_id in self.runs:
                raise ValueError("fresh active Run window required")
            if str(UUID(run_id)) != run_id or not UUID(run_id).int or not 0 < timeout <= 10:
                raise ValueError("exact Run and bounded barrier timeout required")
            _checksum(plan_checksum)
            _checksum(scope_checksum)
            self.runs.add(run_id)
            try:
                self.fds.flush()
            except Exception:
                self.gaps.add("opening_flush_failed")
                raise
            opening = {
                "run_id": run_id,
                "plan_checksum": plan_checksum,
                "scope_checksum": scope_checksum,
                "requested_at": _now(),
                "before_barrier_checkpoint": self.checkpoint(),
                "barriers": {},
                "opening_available": False,
            }
            with self.guard:
                for stream in self.streams.values():
                    stream.marker_ack, stream.tail = None, b""
                    stream.body_chunks, stream.body_bytes = [], 0
                self.window = opening
            for stream in self.streams.values():
                marker = b"\x00GRIDCREW-OUTPUT-BARRIER:" + secrets.token_bytes(32) + b"\x00"
                if _hash(marker) in self.used_markers:
                    self.gaps.add("barrier_nonce_reused")
                    raise ValueError("one-time owner-generated marker required")
                self.used_markers.add(_hash(marker))
                if len(marker) > self.fds.pipe_bound(stream.fd):
                    self.gaps.add("barrier_exceeds_atomic_pipe_bound")
                    raise ValueError("atomic owned-pipe marker required")
                with self.guard:
                    stream.marker, stream.marker_ack, stream.tail = marker, None, b""
                    stream.ack.clear()
                self._emit(
                    "barrier_intent",
                    {
                        **opening,
                        "stream": stream.name,
                        "fd": stream.fd,
                        "marker_sha256": _hash(marker),
                        "marker_bytes": len(marker),
                    },
                    marker,
                    strict=True,
                )
                writer = threading.Thread(
                    target=self._write_marker, args=(stream, marker), daemon=True
                )
                self.writers.append(writer)
                writer.start()
            deadline = time.monotonic() + timeout
            for stream in self.streams.values():
                if not stream.ack.wait(max(0, deadline - time.monotonic())):
                    with self.guard:
                        self.gaps.add("opening_barrier_unavailable")
            with self.guard:
                opening["barriers"] = {name: s.marker_ack for name, s in self.streams.items()}
                opening["opening_available"] = (
                    all(s.marker_ack is not None for s in self.streams.values()) and not self.gaps
                )
                opening["acknowledged_at"] = _now()
                self.window = opening
            if not self._emit("run_opening", opening):
                opening["opening_available"] = False
            return {**opening, "scope_completeness_claimed": False}

    def _restore(self) -> None:
        for stream in self.streams.values():
            try:
                self.fds.redirect(stream.original, stream.fd)
            except Exception:
                self.gaps.add("fd_restore_failed")
            for fd in (stream.original, stream.writer):
                if fd > 2:
                    try:
                        self.fds.close(fd)
                    except OSError:
                        self.gaps.add("owned_fd_close_failed")

    def stop(self, *, timeout: float = 3) -> dict[str, Any]:
        with self.control:
            if not self.active or not 0 < timeout <= 10:
                raise ValueError("one active capture and bounded shutdown required")
            try:
                self.fds.flush()
            except Exception:
                self.gaps.add("final_flush_failed")
            self._restore()
            self.active, self.stopped = False, True
            deadline = time.monotonic() + timeout
            for thread in [*(s.thread for s in self.streams.values()), *self.writers]:
                if thread is not None:
                    thread.join(max(0, deadline - time.monotonic()))
                    if thread.is_alive():
                        self.gaps.add("drain_timeout_or_residual_writer")
            return self.checkpoint()

    def close_window(self) -> dict[str, Any]:
        with self.guard:
            if self.window is None:
                raise ValueError("actual Run opening required")
            gaps = set(self.gaps)
            streams = {}
            for name, s in self.streams.items():
                ack = self.window["barriers"].get(name)
                start = ack["after_marker_offset"] if ack else None
                if (
                    start is None
                    or s.eof_at is None
                    or s.pending
                    or self.active
                    or s.read_bytes != s.archived_bytes
                    or s.discarded_bytes
                    or s.body_bytes != s.read_bytes - start
                ):
                    gaps.add("output_window_not_closed")
                streams[name] = {
                    "start_offset": start,
                    "end_offset": s.read_bytes,
                    "body_bytes": s.read_bytes - start if start is not None else None,
                    "eof_at": s.eof_at,
                    "archived_bytes": s.archived_bytes,
                    "discarded_bytes": s.discarded_bytes,
                    "body_archived_bytes": s.body_bytes,
                    "chunks": [dict(row) for row in s.body_chunks],
                }
            result: dict[str, Any] = {
                "epoch": self.epoch,
                "identity": self.identity,
                "opening": self.window,
                "closing_checkpoint": self.checkpoint(),
                "streams": streams,
                "closed_at": _now(),
                "gaps": sorted(gaps),
                "output_slice_consistent": not gaps,
                "native_exit": None,
                "process_stop_claimed": False,
                "scope_completeness_claimed": False,
                "independent_requirements": [
                    "startup_binding_and_quiescence_provenance",
                    "parent_launcher_waitpid_original",
                    "whole_process_tail_coverage",
                    "M1_current_authorization_and_privacy_verifier",
                ],
            }
            if not self._emit("run_closing", result):
                result["gaps"] = sorted(set(result["gaps"]) | self.gaps)
                result["output_slice_consistent"] = False
            self.window = None
            return result


def parent_waitpid_observation(
    identity: dict[str, Any], waited_pid: int, wait_status: int, original_checksum: str
) -> dict[str, Any]:
    """Parent-side adapter only: it never calls waitpid or invents an exit event.

    The launcher must provide its actual waitpid return and archived original pin.
    This checks association/decodes native status; provenance remains independently checked.
    """
    _checksum(original_checksum)
    if (
        os.getpid() != identity["ppid"]
        or type(waited_pid) is not int
        or waited_pid != identity["pid"]
        or type(wait_status) is not int
        or not 0 <= wait_status <= 65535
        or not (os.WIFEXITED(wait_status) or os.WIFSIGNALED(wait_status))
    ):
        raise ValueError("actual parent and terminal original waitpid association required")
    signaled = os.WIFSIGNALED(wait_status)
    code = None if signaled else os.WEXITSTATUS(wait_status)
    return {
        "pid": waited_pid,
        "parent_pid": os.getpid(),
        "wait_status": wait_status,
        "exit_code": code,
        "signal": os.WTERMSIG(wait_status) if signaled else None,
        "original_checksum": original_checksum,
        "observed_at": _now(),
        "gaps": ["native_signal_or_nonzero_exit"] if signaled or code != 0 else [],
        "scope_completeness_claimed": False,
    }
