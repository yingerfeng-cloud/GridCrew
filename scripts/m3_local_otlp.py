"""Owned bounded loopback OTLP receiver for explicit prepared-runtime processes.

The existing locked OTLP/gRPC dependencies are reused. This is telemetry capture,
never a business execution, model-send, permission or acceptance authority.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import selectors
import signal
import stat
import subprocess
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import grpc  # type: ignore[import-untyped]
from gridcrew_observability.export_binding import LocalOtlpBinding, bind_local_otlp
from gridcrew_observability.privacy_otlp import MAX_ATTEMPTS
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)

from scripts.m3_database_support import ROOT, controlled_environment
from scripts.m3_funding_continuity import private_directory

if TYPE_CHECKING:
    from scripts.m3_privacy_otlp_window import OwnedOtlpControlClient

MAX_BATCH_BYTES = 4 * 1024 * 1024
MAX_CAPTURE_BYTES = 512 * 1024 * 1024
MAX_CAPTURE_BATCHES = MAX_ATTEMPTS
# A full 32768-batch index is about 11 MiB with the receiver's fixed row schema.
# Configuration inputs retain their separate 4 MiB limit.
MAX_RECEIVER_MANIFEST_BYTES = 16 * 1024 * 1024


def read_receiver_manifest(path: Path) -> dict[str, Any]:
    """Read the complete closed receiver index, retaining strict private-file checks."""
    if path.name != "receiver.json" or any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError("Exact owned receiver manifest required")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_uid != os.getuid()
            or before.st_nlink != 1
            or before.st_size > MAX_RECEIVER_MANIFEST_BYTES
        ):
            raise ValueError("Bounded owned regular 0600 receiver manifest required")
        raw = stream.read(MAX_RECEIVER_MANIFEST_BYTES + 1)
        after = os.fstat(stream.fileno())
        stable = (
            "st_dev",
            "st_ino",
            "st_uid",
            "st_mode",
            "st_nlink",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
        )
        if len(raw) != before.st_size or any(
            getattr(before, key) != getattr(after, key) for key in stable
        ):
            raise ValueError("Complete receiver manifest changed during read")

    def pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in values:
            if key in result:
                raise ValueError("Receiver manifest cannot contain duplicate JSON members")
            result[key] = value
        return result

    value = json.loads(raw, object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise ValueError("Receiver manifest requires an explicit JSON object")
    return value


class Receiver:
    def __init__(self, directory: Path, token: str, instance: str) -> None:
        private_directory(directory)
        self.directory, self.token, self.instance = directory, token, instance
        self.parent_pid = os.getppid()
        self.fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.guard = threading.Lock()
        self.rows: list[dict[str, Any]] = []
        self.bytes = self.failures = self.rejected = 0

    def store_window(self, phase: str, document: dict[str, Any]) -> None:
        if phase not in {"opening", "closing", "capture"}:
            raise ValueError("Fixed owned source boundary required")
        name = f"window-{UUID(document['window_id'])}-{phase}.json"
        raw = json.dumps(document, sort_keys=True).encode()
        descriptor = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd
        )
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())

    def receive(self, kind: str, raw: bytes, context: Any) -> Any:
        header = dict(context.invocation_metadata()).get("x-gridcrew-local-telemetry", "")
        if (
            not isinstance(header, str)
            or len(header) != 64
            or any(c not in "0123456789abcdef" for c in header)
            or not secrets.compare_digest(header, self.token)
        ):
            with self.guard:
                self.rejected += 1
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "Private telemetry source required")
        request = ExportTraceServiceRequest if kind == "traces" else ExportMetricsServiceRequest
        response = ExportTraceServiceResponse if kind == "traces" else ExportMetricsServiceResponse
        try:
            if not raw or len(raw) > MAX_BATCH_BYTES:
                raise ValueError("bounded OTLP batch required")
            request.FromString(raw)  # Parse independently, keep the actual received bytes.
            with self.guard:
                if (
                    self.bytes + len(raw) > MAX_CAPTURE_BYTES
                    or len(self.rows) >= MAX_CAPTURE_BATCHES
                ):
                    raise ValueError("private OTLP capture is full")
                digest = hashlib.sha256(raw).hexdigest()
                name = f"{len(self.rows) + 1:06d}-{kind}-{digest}.pb"
                descriptor = os.open(
                    name,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=self.fd,
                )
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                self.rows.append(
                    {
                        "sequence": len(self.rows) + 1,
                        "kind": kind,
                        "file": name,
                        "bytes": len(raw),
                        "sha256": digest,
                        "received_at": datetime.now(UTC).isoformat(),
                    }
                )
                self.bytes += len(raw)
            return response()
        except Exception:
            with self.guard:
                self.failures += 1
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "Private telemetry was not captured")

    def close(self, drained: bool = True) -> None:
        with self.guard:
            value = {
                "schema_version": 1,
                "profile": "gridcrew.local-otlp-receive.v1",
                "instance": self.instance,
                "pid": os.getpid(),
                "parent_pid": self.parent_pid,
                "receiver_closed": True,
                "receiver_drained": drained,
                "received_bytes": self.bytes,
                "failed_requests": self.failures,
                "rejected_requests": self.rejected,
                "batches": self.rows,
                "scope_completeness_claimed": False,
            }
            try:
                descriptor = os.open(
                    "receiver.json",
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=self.fd,
                )
                with os.fdopen(descriptor, "w") as stream:
                    stream.write(json.dumps(value, indent=2) + "\n")
            finally:
                os.close(self.fd)


def receive(directory: Path) -> None:
    # The nonce arrives through a private pipe, never argv, environment or output.
    raw = sys.stdin.buffer.readline(4097)
    value = json.loads(raw)
    token = value.get("token")
    if (
        len(raw) > 4096
        or not isinstance(token, str)
        or len(token) != 64
        or any(c not in "0123456789abcdef" for c in token)
    ):
        raise ValueError("Explicit private telemetry nonce required")
    instance = str(uuid4())
    receiver = Receiver(directory, token, instance)
    publisher_instance = value.get("privacy_publisher_instance")
    windows = None
    if publisher_instance is not None:
        from scripts.m3_privacy_otlp_window import OwnedOtlpWindows

        windows = OwnedOtlpWindows(receiver, publisher_instance)
    server = grpc.server(
        ThreadPoolExecutor(max_workers=2),
        options=(("grpc.max_receive_message_length", MAX_BATCH_BYTES),),
    )
    for service, kind in (("trace", "traces"), ("metrics", "metrics")):
        name = "TraceService" if service == "trace" else "MetricsService"
        method = grpc.unary_unary_rpc_method_handler(
            lambda body, context, selected=kind: (windows or receiver).receive(
                selected, body, context
            ),
            request_deserializer=lambda body: body,
            response_serializer=lambda response: response.SerializeToString(),
        )
        server.add_generic_rpc_handlers(
            (
                grpc.method_handlers_generic_handler(
                    f"opentelemetry.proto.collector.{service}.v1.{name}", {"Export": method}
                ),
            )
        )
    if windows is not None:
        server.add_generic_rpc_handlers((windows.handlers(),))
    port = server.add_insecure_port("127.0.0.1:0")
    if not 1024 <= port <= 65535:
        raise ValueError("Owned loopback telemetry bind failed")
    stopped = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *args: stopped.set())

    def stop_when_owner_pipe_closes() -> None:
        # Keep the original private pipe open for the receiver's lifetime. Kernel
        # EOF also covers a publisher killed before its context's finally block.
        # No PID polling or business execution is delegated to this child.
        try:
            sys.stdin.buffer.read(1)
        finally:
            stopped.set()

    server.start()
    threading.Thread(target=stop_when_owner_pipe_closes, name="m3-otlp-owner", daemon=True).start()
    print(
        json.dumps(
            {"pid": os.getpid(), "parent_pid": os.getppid(), "instance": instance, "port": port}
        ),
        flush=True,
    )
    try:
        stopped.wait()
    finally:
        drained = server.stop(3).wait(5)
        if windows is not None:
            windows.finish_capture()
        receiver.close(drained)
        if not drained:
            raise RuntimeError("Owned telemetry receiver did not drain")


@dataclass(slots=True, repr=False)
class LocalOtlpSession:
    directory: Path
    process: subprocess.Popen[bytes] = field(repr=False)
    endpoint: str
    instance: str
    privacy_publisher_instance: UUID | None = None
    _private_nonce: str | None = field(default=None, repr=False)

    def privacy_window_control(self) -> OwnedOtlpControlClient:
        if self.privacy_publisher_instance is None or self._private_nonce is None:
            raise ValueError("Explicit owned privacy publisher required")
        from scripts.m3_privacy_otlp_window import (
            MAX_CONTROL_RESPONSE_BYTES,
            OwnedOtlpControlClient,
        )

        channel = grpc.insecure_channel(
            self.endpoint.removeprefix("http://"),
            options=(
                ("grpc.enable_http_proxy", 0),
                ("grpc.enable_retries", 0),
                ("grpc.max_receive_message_length", MAX_CONTROL_RESPONSE_BYTES),
            ),
        )
        return OwnedOtlpControlClient(channel, self._private_nonce)

    def summary(self) -> dict[str, Any]:
        return {
            "directory": str(self.directory),
            "pid": self.process.pid,
            "publisher_pid": os.getpid(),
            "endpoint": self.endpoint,
            "instance": self.instance,
            "receiver_exit_code": self.process.poll(),
            "completeness_claimed": False,
        }


@contextmanager
def local_otlp(
    directory: Path,
    role: str,
    *,
    enabled: bool = False,
    privacy_publisher_instance: UUID | None = None,
) -> Iterator[LocalOtlpSession]:
    if enabled is not True or role not in {"agent", "tool", "artifact", "api", "dispatcher"}:
        raise ValueError("Explicit prepared telemetry capture required")
    if os.environ.get("OTEL_SDK_DISABLED", "false").lower() == "true":
        raise ValueError("Prepared telemetry requires the recording SDK")
    private_directory(directory)
    output = directory / f"telemetry-{role}-{uuid4().hex}"
    output.mkdir(mode=0o700)
    environment = controlled_environment(os.environ)
    environment.update(PYTHONPATH=str(ROOT), GRIDCREW_ENV_FILE=str(output / "no-environment-file"))
    token = secrets.token_hex(32)
    child = None
    raw = b""
    with (output / "receiver.stderr.log").open("xb") as errors:
        os.chmod(output / "receiver.stderr.log", 0o600)
        try:
            child = subprocess.Popen(
                [sys.executable, "-m", "scripts.m3_local_otlp", "--receive", str(output)],
                cwd=ROOT,
                env=environment,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
                # A terminal SIGINT must let the publisher drain before its
                # explicitly owned receiver is stopped in this context's cleanup.
                start_new_session=True,
            )
            assert child.stdin is not None and child.stdout is not None
            child.stdin.write(
                json.dumps(
                    {
                        "token": token,
                        **(
                            {"privacy_publisher_instance": str(privacy_publisher_instance)}
                            if privacy_publisher_instance is not None
                            else {}
                        ),
                    }
                ).encode()
                + b"\n"
            )
            child.stdin.flush()
            with selectors.DefaultSelector() as ready:
                ready.register(child.stdout, selectors.EVENT_READ)
                if not ready.select(timeout=5):
                    raise RuntimeError("Owned telemetry receiver startup timed out")
                raw = os.read(child.stdout.fileno(), 4097)
            if not raw or len(raw) > 4096 or not raw.endswith(b"\n"):
                raise RuntimeError("Owned telemetry receiver startup receipt is unavailable")
            handshake = json.loads(raw)
            port = handshake.get("port")
            instance = handshake.get("instance")
            if (
                child.poll() is not None
                or handshake.get("pid") != child.pid
                or handshake.get("parent_pid") != os.getpid()
                or type(port) is not int
                or not 1024 <= port <= 65535
                or not isinstance(instance, str)
                or str(UUID(instance)) != instance
            ):
                raise RuntimeError("Owned telemetry receiver identity differs")
            session = LocalOtlpSession(
                output,
                child,
                f"http://127.0.0.1:{port}",
                instance,
                privacy_publisher_instance,
                token if privacy_publisher_instance else None,
            )
            with bind_local_otlp(LocalOtlpBinding(session.endpoint, token)):
                yield session
        finally:
            if child is not None:
                if child.stdin is not None:
                    child.stdin.close()
                    child.stdin = None
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=3)
                if child.stdout is not None:
                    tail = child.stdout.read(1024 * 1024 + 1)
                    descriptor = os.open(
                        output / "receiver.stdout.log",
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o600,
                    )
                    with os.fdopen(descriptor, "wb") as stream:
                        stream.write(raw + tail)
                    child.stdout.close()
                    if len(tail) > 1024 * 1024:
                        raise RuntimeError("Owned telemetry output exceeded its bound")
        if child is not None and child.returncode != 0:
            raise RuntimeError("Owned telemetry receiver did not close successfully")
        observed = read_receiver_manifest(output / "receiver.json")
        if (
            observed["failed_requests"]
            or not observed["receiver_drained"]
            or (privacy_publisher_instance is not None and observed["rejected_requests"])
        ):
            raise RuntimeError("Owned telemetry capture is incomplete")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receive", type=Path, required=True)
    args = parser.parse_args()
    try:
        receive(args.receive)
    except Exception as error:
        print(f"Local telemetry receiver stopped ({type(error).__name__}).", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
