"""Actual receiver Python/codec path with memory FD/fsync/context/channel ports only.

No real open/fsync/receiver process/socket/channel/server/Key is used. These tests
prove local state/bytes/ordering, not a real capture or complete privacy window.
"""

import copy
import hashlib
import importlib.util
import io
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import grpc  # type: ignore[import-untyped]
import pytest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.metrics.v1.metrics_pb2 import ResourceMetrics
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans

ROOT = Path(__file__).parents[1]


def load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


m = load("private_otlp_windows", ROOT / "scripts/m3_privacy_otlp_window.py")
r = load("private_otlp_receiver_for_windows", ROOT / "scripts/m3_local_otlp.py")


class Abort(Exception):
    def __init__(self, code: grpc.StatusCode) -> None:
        self.code = code


class Context:
    def __init__(self, pairs: list[tuple[str, str]]) -> None:
        self.pairs = pairs
        self.trailing: list[tuple[str, str]] | None = None
        self.before_ack: Any = None

    def invocation_metadata(self) -> Any:
        return self.pairs

    def abort(self, code: grpc.StatusCode, detail: str) -> None:
        raise Abort(code)

    def set_trailing_metadata(self, value: Any) -> None:
        if self.before_ack:
            self.before_ack()
        self.trailing = value


class MemoryFiles:
    O_WRONLY, O_CREAT, O_EXCL, O_NOFOLLOW = os.O_WRONLY, os.O_CREAT, os.O_EXCL, os.O_NOFOLLOW

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.names: dict[int, str] = {}
        self.synced: list[str] = []
        self.failure: str | None = None
        self.entered = threading.Event()
        self.release: threading.Event | None = None

    def open(self, name: str, flags: int, mode: int, *, dir_fd: int) -> int:
        assert mode == 0o600 and dir_fd == 37 and flags & self.O_EXCL
        if name in self.files:
            raise FileExistsError("retained original")
        fd = len(self.names) + 100
        self.names[fd] = name
        self.files[name] = b""
        return fd

    def fdopen(self, fd: int, mode: str) -> Any:
        assert mode == "wb"
        owner = self

        class Stream(io.BytesIO):
            def fileno(self) -> int:
                return fd

            def flush(self) -> None:
                owner.files[owner.names[fd]] = self.getvalue()

            def __exit__(self, *args: Any) -> None:
                self.flush()
                self.close()

        return Stream()

    def fsync(self, fd: int) -> None:
        name = self.names[fd]
        if self.failure and name.endswith(self.failure):
            raise OSError("synthetic durable write failure")
        if name.endswith(".pb") and self.release is not None:
            self.entered.set()
            assert self.release.wait(1)
        self.synced.append(name)


def fixture(monkeypatch: Any) -> tuple[Any, Any, MemoryFiles]:
    memory = MemoryFiles()
    monkeypatch.setattr(r, "os", memory)
    receiver = r.Receiver.__new__(r.Receiver)
    receiver.token, receiver.instance = "a" * 64, str(uuid4())
    receiver.fd, receiver.guard, receiver.rows = 37, threading.Lock(), []
    receiver.bytes = receiver.failures = receiver.rejected = 0
    receiver.close = lambda *_: pytest.fail("window close must not stop receiver")
    windows = m.OwnedOtlpWindows(receiver, str(uuid4()))
    return windows, receiver, memory


def identity(windows: Any) -> dict[str, Any]:
    return {
        "window_id": str(uuid4()),
        "run_id": str(uuid4()),
        "publisher_instance": windows.publisher,
        "receiver_instance": windows.receiver.instance,
        "opening_sequence": windows.sequence,
        "opening_bytes": windows.bytes,
    }


def auth(windows: Any) -> Context:
    return Context([("x-gridcrew-local-telemetry", windows.receiver.token)])


def control(windows: Any, action: str, window: Any) -> dict[str, Any]:
    result = json.loads(windows.control(action, json.dumps(window).encode(), auth(windows)))
    assert isinstance(result, dict)
    return result


def data_context(windows: Any, window: Any, raw: bytes) -> Context:
    return Context(
        auth(windows).pairs
        + [
            (m.PREFIX + key, str(value))
            for key, value in {
                "publisher": windows.publisher,
                "receiver": windows.receiver.instance,
                "window": window["window_id"],
                "run": window["run_id"],
                "sequence": windows.sequence + 1,
                "sha256": hashlib.sha256(raw).hexdigest(),
            }.items()
        ]
    )


def trace_bytes() -> bytes:
    return ExportTraceServiceRequest(resource_spans=[ResourceSpans()]).SerializeToString()


def test_exact_trace_and_metric_bytes_each_fsync_once_before_ack_and_live_close(
    monkeypatch: Any,
) -> None:
    windows, receiver, memory = fixture(monkeypatch)
    window = identity(windows)
    assert control(windows, "Open", window) == window
    payloads = [
        ("traces", trace_bytes()),
        (
            "metrics",
            ExportMetricsServiceRequest(resource_metrics=[ResourceMetrics()]).SerializeToString(),
        ),
    ]
    for kind, raw in payloads:
        context = data_context(windows, window, raw)
        context.before_ack = lambda: (
            None if memory.synced[-1].endswith(".pb") else pytest.fail("ack before fsync")
        )
        windows.receive(kind, raw, context)
        assert context.trailing is not None
        assert dict(context.trailing)[m.PREFIX + "receiver"] == receiver.instance
        assert dict(context.trailing)[m.PREFIX + "sha256"] == hashlib.sha256(raw).hexdigest()
    closing = control(windows, "Close", window)
    assert windows.window is None and receiver.fd == 37
    assert closing["receiver_drained"] is True and closing["failed_requests"] == 0
    assert closing["requests"] == windows.requests
    assert closing["closing_bytes"] == sum(len(raw) for _, raw in payloads) == receiver.bytes
    assert [raw for name, raw in memory.files.items() if name.endswith(".pb")] == [
        raw for _, raw in payloads
    ]
    assert len(memory.synced) == len(memory.files) == 4
    assert json.loads(memory.files[f"window-{window['window_id']}-closing.json"]) == closing


def test_two_distinct_windows_keep_global_seq_and_separate_request_prefixes(
    monkeypatch: Any,
) -> None:
    windows, _, memory = fixture(monkeypatch)
    prior = 0
    for _ in range(2):
        window = identity(windows)
        assert window["opening_sequence"] == prior
        control(windows, "Open", window)
        raw = trace_bytes()
        windows.receive("traces", raw, data_context(windows, window, raw))
        closing = control(windows, "Close", window)
        assert len(closing["requests"]) == 1
        prior += 1
        assert closing["requests"][0]["sequence"] == closing["closing_sequence"] == prior
    assert len([name for name in memory.files if name.endswith("-closing.json")]) == 2


@pytest.mark.parametrize(
    "damage", ["publisher", "receiver", "window", "run", "sequence", "sha256", "duplicate"]
)
def test_cross_identity_sequence_digest_or_duplicate_metadata_never_reaches_original_receiver(
    monkeypatch: Any, damage: str
) -> None:
    windows, receiver, _ = fixture(monkeypatch)
    window = identity(windows)
    control(windows, "Open", window)
    raw = trace_bytes()
    context = data_context(windows, window, raw)
    if damage == "duplicate":
        context.pairs.append(context.pairs[-1])
    else:
        context.pairs = [(k, "wrong" if k == m.PREFIX + damage else v) for k, v in context.pairs]
    with pytest.raises(ValueError):
        windows.receive("traces", raw, context)
    assert not receiver.rows and context.trailing is None
    closing = control(windows, "Close", window)
    assert closing["failed_requests"] == 1 and closing["unavailable_codes"]


@pytest.mark.parametrize("duplicate", [False, True])
def test_nonce_authentication_failure_poison_is_not_reset_by_later_open(
    monkeypatch: Any, duplicate: bool
) -> None:
    windows, _, _ = fixture(monkeypatch)
    context = auth(windows)
    if duplicate:
        context.pairs *= 2
    else:
        context.pairs = [("x-gridcrew-local-telemetry", "b" * 64)]
    window = identity(windows)
    with pytest.raises(Abort) as actual:
        windows.control("Open", json.dumps(window).encode(), context)
    assert actual.value.code == grpc.StatusCode.UNAUTHENTICATED
    with pytest.raises(Abort):
        control(windows, "Open", window)
    assert windows.poison and windows.rejected >= 2


@pytest.mark.parametrize("phase", ["opening", "closing"])
def test_boundary_fsync_failure_does_not_commit_state_or_allow_clean_followup(
    monkeypatch: Any, phase: str
) -> None:
    windows, _, memory = fixture(monkeypatch)
    window = identity(windows)
    if phase == "closing":
        control(windows, "Open", window)
    memory.failure = "-" + phase + ".json"
    with pytest.raises(OSError):
        control(windows, "Open" if phase == "opening" else "Close", window)
    assert windows.window is None if phase == "opening" else windows.window == window
    assert windows.closed is None and windows.failures == 1 and windows.poison
    memory.failure = None
    with pytest.raises(Abort):
        control(windows, "Open", identity(windows))
    assert windows.failures == 1


def test_failed_physical_fsync_retains_unknown_original_without_advancing_or_ack(
    monkeypatch: Any,
) -> None:
    windows, receiver, memory = fixture(monkeypatch)
    window = identity(windows)
    control(windows, "Open", window)
    memory.failure = ".pb"
    raw = trace_bytes()
    context = data_context(windows, window, raw)
    with pytest.raises(Abort):
        windows.receive("traces", raw, context)
    assert context.trailing is None and windows.sequence == 0 and not receiver.rows
    assert any(value == raw for name, value in memory.files.items() if name.endswith(".pb"))
    memory.failure = None
    closing = control(windows, "Close", window)
    assert closing["failed_requests"] == 1 and closing["requests"] == []


def test_inspect_catches_late_export_while_original_closing_stays_immutable(
    monkeypatch: Any,
) -> None:
    windows, _, memory = fixture(monkeypatch)
    window = identity(windows)
    control(windows, "Open", window)
    closing = control(windows, "Close", window)
    saved = copy.deepcopy(memory.files)
    raw = trace_bytes()
    with pytest.raises(ValueError):
        windows.receive("traces", raw, data_context(windows, window, raw))
    inspection = control(windows, "Inspect", window)
    assert closing["failed_requests"] == 0 and inspection["failed_requests"] == 1
    assert inspection["unavailable_codes"] and memory.files == saved


def test_duplicate_physical_seq_is_not_a_second_durable_export(monkeypatch: Any) -> None:
    windows, receiver, _ = fixture(monkeypatch)
    window = identity(windows)
    control(windows, "Open", window)
    raw = trace_bytes()
    context = data_context(windows, window, raw)
    windows.receive("traces", raw, context)
    with pytest.raises(ValueError):
        windows.receive("traces", raw, context)
    assert len(receiver.rows) == windows.sequence == 1


def test_receive_and_close_share_the_actual_durable_prefix_lock(monkeypatch: Any) -> None:
    windows, _, memory = fixture(monkeypatch)
    window = identity(windows)
    control(windows, "Open", window)
    memory.release = threading.Event()
    closed = []
    errors = []
    raw = trace_bytes()

    def receive() -> None:
        try:
            windows.receive("traces", raw, data_context(windows, window, raw))
        except BaseException as error:
            errors.append(error)

    def close() -> None:
        try:
            closed.append(control(windows, "Close", window))
        except BaseException as error:
            errors.append(error)

    sender = threading.Thread(target=receive)
    sender.start()
    assert memory.entered.wait(0.5)
    closer = threading.Thread(target=close)
    closer.start()
    assert not closed
    memory.release.set()
    sender.join(1)
    closer.join(1)
    assert not sender.is_alive() and not closer.is_alive() and not errors
    assert closed[0]["closing_sequence"] == 1 and len(closed[0]["requests"]) == 1


def test_control_client_uses_only_owned_channel_and_roundtrips_actual_saved_originals(
    monkeypatch: Any,
) -> None:
    windows, _, memory = fixture(monkeypatch)
    calls = []

    def unary(path: str) -> Any:
        def call(raw: bytes, metadata: Any, timeout: int) -> bytes:
            calls.append((path, metadata, timeout))
            result = windows.control(path.rsplit("/", 1)[-1], raw, Context(list(metadata)))
            assert isinstance(result, bytes)
            return result

        return call

    client = m.OwnedOtlpControlClient(SimpleNamespace(unary_unary=unary), windows.receiver.token)
    window = identity(windows)
    assert client.open(window) == window
    assert client.close(window) == client.inspect(window)
    assert [p.rsplit("/", 1)[-1] for p, _, _ in calls] == ["Open", "Close", "Inspect"]
    assert len(memory.files) == len(memory.synced) == 2


@pytest.mark.parametrize("case", ["array", "unbound", "oversize"])
def test_control_client_rejects_unbound_or_oversized_response(case: str) -> None:
    response = {
        "array": b"[]",
        "unbound": b"{}",
        "oversize": b"x" * (m.MAX_CONTROL_RESPONSE_BYTES + 1),
    }[case]
    client = m.OwnedOtlpControlClient(
        SimpleNamespace(unary_unary=lambda _: lambda *args, **kwargs: response), "a" * 64
    )
    window = {
        "window_id": str(uuid4()),
        "run_id": str(uuid4()),
        "publisher_instance": str(uuid4()),
        "receiver_instance": str(uuid4()),
        "opening_sequence": 0,
        "opening_bytes": 0,
    }
    with pytest.raises(ValueError):
        client.open(window)
