"""Only fake FD pipes and identity ports. Never real ps, dup2, sockets or child processes."""

import copy
import os
import queue
import secrets
import subprocess
import sys
import threading
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_observability import privacy_process as m


class FakeFDs:
    def __init__(self) -> None:
        self.next_fd = 10
        self.map: dict[int, Any] = {1: "original-stdout", 2: "original-stderr"}
        self.states: list[Any] = []
        self.hold_eof = False
        self.partial_write = False
        self.split_marker = False
        self.before_write: Any = None
        self.after_marker: dict[int, bytes] = {}
        self.lock = threading.Lock()
        self.redirects: list[tuple[int, int]] = []

    def _fd(self, value: Any) -> int:
        self.next_fd += 1
        self.map[self.next_fd] = value
        return self.next_fd

    def dup(self, fd: int) -> int:
        return self._fd(self.map[fd])

    def pipe(self) -> tuple[int, int]:
        state = SimpleNamespace(queue=queue.Queue(), writers=1)
        self.states.append(state)
        return self._fd(("read", state)), self._fd(("write", state))

    def _release(self, value: Any) -> None:
        if isinstance(value, tuple) and value[0] == "write":
            value[1].writers -= 1
            if value[1].writers == 0 and not self.hold_eof:
                value[1].queue.put(b"")

    def redirect(self, source: int, destination: int) -> None:
        with self.lock:
            self.redirects.append((source, destination))
            self._release(self.map[destination])
            self.map[destination] = self.map[source]
            value = self.map[source]
            if isinstance(value, tuple) and value[0] == "write":
                value[1].writers += 1

    def close(self, fd: int) -> None:
        with self.lock:
            self._release(self.map.pop(fd))

    def read(self, fd: int, bound: int) -> bytes:
        value = self.map[fd][1].queue.get(timeout=2)
        assert isinstance(value, bytes)
        return value

    def write(self, fd: int, raw: bytes) -> int:
        if self.before_write is not None:
            self.before_write(fd, raw)
        emitted = raw[:-1] if self.partial_write else raw
        body = emitted + self.after_marker.get(fd, b"")
        chunks = [body[:7], body[7:19], body[19:]] if self.split_marker else [body]
        for chunk in chunks:
            if chunk:
                self.map[fd][1].queue.put(chunk)
        return len(emitted)

    def feed(self, fd: int, raw: bytes) -> None:
        self.map[fd][1].queue.put(raw)

    def release_eof(self) -> None:
        for state in self.states:
            state.queue.put(b"")

    def pipe_bound(self, fd: int) -> int:
        return 4096

    def flush(self) -> None:
        pass


def fixture() -> tuple[m.ProcessOutputCapture, FakeFDs, list[Any]]:
    events: list[Any] = []
    fds = FakeFDs()
    binding = m.StartupBinding("agent", "/bound/source", "1" * 64, "2" * 64)
    capture = m.ProcessOutputCapture(
        binding,
        lambda kind, row, raw: events.append((kind, copy.deepcopy(row), raw)),
        enabled=True,
        fds=fds,
        identity_probe=lambda: {"pid": 777, "uid": 501, "ppid": 111, "native_started": "fixed"},
    )
    return capture, fds, events


def opening(capture: m.ProcessOutputCapture, timeout: float = 0.5) -> dict[str, Any]:
    return capture.open_window(str(uuid4()), "3" * 64, "4" * 64, timeout=timeout)


def test_disabled_before_identity_sink_or_any_FD_operation() -> None:
    with pytest.raises(ValueError, match="disabled"):
        m.ProcessOutputCapture(
            m.StartupBinding("agent", "/bound/source", "1" * 64, "2" * 64),
            lambda *_: pytest.fail("sink"),
            identity_probe=lambda: pytest.fail("probe"),
        )


def test_physical_barrier_excludes_bootstrap_bytes_and_preserves_exact_body() -> None:
    capture, fds, events = fixture()
    fds.split_marker = True
    capture.start()
    fds.feed(1, b"bootstrap-out")
    fds.feed(2, b"bootstrap-err")

    def check_intent(fd: int, raw: bytes) -> None:
        assert any(
            kind == "barrier_intent" and row["fd"] == fd and body == raw
            for kind, row, body in events
        )

    fds.before_write = check_intent
    begin = opening(capture)
    assert begin["opening_available"]
    fds.feed(1, b"actual business bytes\x00\xff")
    fds.feed(2, b"actual error bytes")
    capture.stop()
    closed = capture.close_window()
    assert closed["output_slice_consistent"] and closed["native_exit"] is None
    assert not closed["process_stop_claimed"] and not closed["scope_completeness_claimed"]
    for name, expected in (
        ("stdout", b"actual business bytes\x00\xff"),
        ("stderr", b"actual error bytes"),
    ):
        rows = [
            (row, raw)
            for kind, row, raw in events
            if kind == "output_chunk" and row["stream"] == name
        ]
        body = b"".join(raw for _, raw in rows)
        prior = 0
        for sequence, (row, raw) in enumerate(rows, 1):
            assert row["sequence"] == sequence and row["start_offset"] == prior
            assert row["end_offset"] == prior + len(raw)
            prior = row["end_offset"]
        stream = closed["streams"][name]
        assert body[stream["start_offset"] : stream["end_offset"]] == expected
        assert stream["body_bytes"] == len(expected) and stream["eof_at"]
        scoped_body = b"".join(
            raw for kind, row, raw in events if kind == "run_body_chunk" and row["stream"] == name
        )
        assert scoped_body == expected and stream["body_archived_bytes"] == len(expected)
        assert all(
            row["run_id"] == begin["run_id"] for kind, row, _ in events if kind == "run_body_chunk"
        )
    assert fds.map[1] == "original-stdout" and fds.map[2] == "original-stderr"


def test_zero_body_requires_real_fakepipe_EOF_after_both_markers() -> None:
    capture, _, events = fixture()
    capture.start()
    assert opening(capture)["opening_available"]
    capture.stop()
    closed = capture.close_window()
    assert closed["output_slice_consistent"]
    assert all(s["body_bytes"] == 0 and s["eof_at"] for s in closed["streams"].values())
    assert len([v for v in events if v[0] == "stream_eof"]) == 2


def test_same_read_chunk_marker_tail_is_scoped_body_without_marker_or_bootstrap() -> None:
    capture, fds, events = fixture()
    fds.after_marker = {1: b"body-same-chunk", 2: b"error-same-chunk"}
    capture.start()
    begin = opening(capture)
    assert begin["opening_available"]
    capture.stop()
    closed = capture.close_window()
    assert closed["output_slice_consistent"]
    for name, expected in (("stdout", b"body-same-chunk"), ("stderr", b"error-same-chunk")):
        actual = [
            (row, raw)
            for kind, row, raw in events
            if kind == "run_body_chunk" and row["stream"] == name
        ]
        assert len(actual) == 1 and actual[0][1] == expected
        assert actual[0][0]["start_offset"] == 0
        assert closed["streams"][name]["body_archived_bytes"] == len(expected)


def test_reused_owner_nonce_is_rejected_not_relabelled(monkeypatch: Any) -> None:
    capture, _, _ = fixture()
    capture.start()
    monkeypatch.setattr(secrets, "token_bytes", lambda _: b"a" * 32)
    try:
        with pytest.raises(ValueError, match="one-time"):
            opening(capture)
    finally:
        capture.stop()
    assert "barrier_nonce_reused" in capture.close_window()["gaps"]


def test_sink_failure_is_monotonic_and_never_acknowledges_uncaptured_marker() -> None:
    capture, _, _ = fixture()
    capture.start()
    original = capture.sink

    def fail(kind: str, row: Any, raw: bytes) -> None:
        if kind == "output_chunk":
            raise OSError("synthetic sink failure")
        original(kind, row, raw)

    capture.sink = fail
    assert not opening(capture, 0.03)["opening_available"]
    capture.sink = original
    capture.stop()
    result = capture.close_window()
    assert not result["output_slice_consistent"]
    assert "sink_failed" in result["gaps"] and "opening_barrier_unavailable" in result["gaps"]


def test_partial_marker_never_opens_a_Run() -> None:
    capture, fds, _ = fixture()
    fds.partial_write = True
    capture.start()
    assert not opening(capture, 0.03)["opening_available"]
    capture.stop()
    assert "partial_barrier_write" in capture.close_window()["gaps"]


def test_live_stream_checkpoint_or_residual_child_writer_cannot_close() -> None:
    capture, fds, _ = fixture()
    fds.hold_eof = True
    capture.start()
    opening(capture)
    capture.stop(timeout=0.03)
    result = capture.close_window()
    assert not result["output_slice_consistent"]
    assert "drain_timeout_or_residual_writer" in result["gaps"]
    assert all(s["eof_at"] is None for s in result["streams"].values())
    fds.release_eof()
    for stream in capture.streams.values():
        assert stream.thread is not None
        stream.thread.join(0.5)
    assert "drain_timeout_or_residual_writer" in capture.gaps


def test_overflow_preserves_prefix_and_continues_draining_without_success(monkeypatch: Any) -> None:
    capture, fds, _ = fixture()
    capture.start()
    opening(capture)
    monkeypatch.setattr(m, "MAX_STREAM_BYTES", capture.streams["stdout"].read_bytes + 2)
    fds.feed(1, b"over quota body")
    capture.stop()
    result = capture.close_window()
    assert "stream_bound_reached" in result["gaps"]
    assert result["streams"]["stdout"]["discarded_bytes"] == len(b"over quota body")
    assert result["streams"]["stdout"]["eof_at"]


def test_failed_closing_sink_cannot_return_consistent() -> None:
    capture, _, _ = fixture()
    capture.start()
    opening(capture)
    capture.stop()
    old = capture.sink

    def fail(kind: str, row: Any, raw: bytes) -> None:
        if kind == "run_closing":
            raise OSError("closing sink")
        old(kind, row, raw)

    capture.sink = fail
    result = capture.close_window()
    assert not result["output_slice_consistent"] and "sink_failed" in result["gaps"]


def test_probe_is_fixed_SELF_ps_only_and_preserves_native_bytes(monkeypatch: Any) -> None:
    monkeypatch.setattr(os, "getpid", lambda: 777)
    monkeypatch.setattr(os, "getppid", lambda: 111)
    monkeypatch.setattr(os, "getuid", lambda: 501)
    monkeypatch.setattr(sys, "orig_argv", ["python", "canonical_runner.py"])
    raw = b"501 111 Sun Nov  1 10:00:00 2026 python canonical_runner.py\n"

    def run(argv: Any, **kwargs: Any) -> Any:
        assert argv == [
            "/bin/sh",
            "-c",
            'exec "$@" 2>&1',
            "gridcrew-ps",
            "/bin/ps",
            "-p",
            "777",
            "-o",
            "uid=",
            "-o",
            "ppid=",
            "-o",
            "lstart=",
            "-o",
            "command=",
        ]
        assert kwargs["env"] == {"LANG": "C", "LC_ALL": "C"}
        assert kwargs["stdout"] == subprocess.PIPE and kwargs["stderr"] == subprocess.DEVNULL
        return SimpleNamespace(returncode=0, stdout=raw, stderr=b"")

    monkeypatch.setattr(subprocess, "run", run)
    result = m.probe_self()
    assert bytes.fromhex(result["ps_stdout_hex"]) == raw and result["pid"] == 777


@pytest.mark.parametrize(
    ("status", "raw"),
    [
        (1, b"501 111 start command\n"),
        (0, b"501 111 start command\nps: diagnostic\n"),
        (0, b"partial"),
    ],
)
def test_native_identity_rejects_ps_diagnostics_or_incomplete_output(
    monkeypatch: Any, status: int, raw: bytes
) -> None:
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=status, stdout=raw)
    )
    with pytest.raises(ValueError, match="one complete"):
        m.native_process_identity(123)


@pytest.mark.parametrize("status", [0, 3 << 8, 9])
def test_native_exit_requires_actual_parent_and_original_waitpid_association(
    monkeypatch: Any, status: int
) -> None:
    monkeypatch.setattr(os, "getpid", lambda: 111)
    result = m.parent_waitpid_observation({"pid": 777, "ppid": 111}, 777, status, "9" * 64)
    assert bool(result["gaps"]) == (status != 0)
    assert not result["scope_completeness_claimed"]
    with pytest.raises(ValueError):
        m.parent_waitpid_observation({"pid": 888, "ppid": 111}, 777, status, "9" * 64)
