"""Real temporary loopback OTLP receiver tests; no business/model/Docker services."""

import hashlib
import json
import os
import selectors
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import grpc  # type: ignore[import-untyped]
import pytest
from gridcrew_api.errors import GridCrewError
from gridcrew_api.runtime import InfrastructureRuntime
from gridcrew_observability import prometheus as prometheus_module
from gridcrew_observability import runtime as runtime_module
from gridcrew_observability.export_binding import (
    LocalOtlpBinding,
    bind_local_otlp,
    local_otlp_binding,
)
from gridcrew_observability.runtime import configure_observability
from opentelemetry import metrics, trace
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

from scripts import m3_local_otlp as module
from scripts.generate_openapi import generated_settings


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
def test_local_receiver_defaults_closed_before_files_or_processes(
    enabled: Any, monkeypatch: Any
) -> None:
    spawn = Mock(side_effect=AssertionError("must stay closed"))
    monkeypatch.setattr(module, "subprocess", SimpleNamespace(Popen=spawn))
    with pytest.raises(ValueError, match="Explicit prepared"):
        with module.local_otlp(None, "agent", enabled=enabled):  # type: ignore[arg-type]
            pass
    spawn.assert_not_called()
    assert local_otlp_binding() is None


def test_recording_disabled_configuration_is_rejected_before_startup(monkeypatch: Any) -> None:
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    with pytest.raises(ValueError, match="recording SDK"):
        with module.local_otlp(None, "agent", enabled=True):  # type: ignore[arg-type]
            pass


def test_context_binding_is_private_scoped_and_cannot_be_nested() -> None:
    selected = LocalOtlpBinding("http://127.0.0.1:39317", "synthetic-private-nonce")
    assert "synthetic-private-nonce" not in repr(selected)
    with bind_local_otlp(selected):
        assert local_otlp_binding() is selected
        with pytest.raises(ValueError, match="already bound"):
            with bind_local_otlp(selected):
                pass
    assert local_otlp_binding() is None


async def test_unconfigured_metrics_query_is_unavailable_without_reading_another_service(
    monkeypatch: Any,
) -> None:
    open_remote = Mock(side_effect=AssertionError("must not query an unowned endpoint"))
    monkeypatch.setattr(prometheus_module, "urlopen", open_remote)
    runtime = object.__new__(InfrastructureRuntime)
    runtime.settings = generated_settings().model_copy(update={"otel_prometheus_metrics_url": None})
    with pytest.raises(GridCrewError) as error:
        await runtime.query_observability_metrics()
    assert error.value.status_code == 503
    open_remote.assert_not_called()


@pytest.mark.parametrize("owner_end", ["exit", "kill"])
def test_receiver_drains_when_its_only_owner_pipe_writer_exits(
    tmp_path: Path, owner_end: str
) -> None:
    """Real pipe/process EOF, including SIGKILL; no PID polling or model services."""
    tmp_path.chmod(0o700)
    reader, writer = os.pipe()
    open_fds = [reader, writer]
    owner = receiver = None
    try:
        # The separate owner holds the sole remaining writer after this test
        # closes its copy. Killing it must close the receiver even though the
        # receiver runs in a different process group and gets no owner signal.
        owner = subprocess.Popen(
            [sys.executable, "-c", "import os; os.read(0, 1)"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            pass_fds=(writer,),
        )
        receiver = subprocess.Popen(  # noqa: S603 - fixed module and pytest-owned directory
            [sys.executable, "-m", "scripts.m3_local_otlp", "--receive", str(tmp_path)],
            cwd=Path(__file__).resolve().parents[1],
            stdin=reader,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        os.write(writer, json.dumps({"token": "a" * 64}).encode() + b"\n")
        for descriptor in open_fds:
            os.close(descriptor)
        open_fds.clear()
        assert owner is not None and receiver is not None and receiver.stdout is not None
        with selectors.DefaultSelector() as ready:
            ready.register(receiver.stdout, selectors.EVENT_READ)
            assert ready.select(timeout=5), "Receiver did not start"
            handshake = json.loads(os.read(receiver.stdout.fileno(), 4097))
        assert handshake["pid"] == receiver.pid and receiver.poll() is None
        if owner_end == "kill":
            owner.kill()
        else:
            assert owner.stdin is not None
            owner.stdin.write(b"x")
            owner.stdin.flush()
        owner.wait(timeout=5)
        assert receiver.wait(timeout=10) == 0
        manifest = module.read_receiver_manifest(tmp_path / "receiver.json")
        assert manifest["pid"] == receiver.pid
        assert manifest["receiver_closed"] and manifest["receiver_drained"]
        assert not manifest["scope_completeness_claimed"]
        assert manifest["batches"] == [] and manifest["failed_requests"] == 0
    finally:
        for descriptor in open_fds:
            os.close(descriptor)
        for child in (owner, receiver):
            if child is not None:
                if child.poll() is None:
                    child.kill()
                child.communicate(timeout=5)


@pytest.mark.parametrize("role", ["agent", "dispatcher"])
def test_actual_sdk_sends_private_sanitized_trace_and_metrics_to_an_owned_receiver(
    tmp_path: Path,
    monkeypatch: Any,
    role: str,
) -> None:
    tmp_path.chmod(0o700)
    marker = "synthetic-private-telemetry-content"
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "always_off")
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", f"private.attribute={marker}")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("no_proxy", "")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", f"x-unapproved={marker}")
    monkeypatch.setattr(trace, "set_tracer_provider", lambda _: None)
    monkeypatch.setattr(metrics, "set_meter_provider", lambda _: None)
    monkeypatch.setattr(runtime_module, "_configure_logging", lambda _: None)
    service = "gridcrew-worker-agent" if role == "agent" else "gridcrew-dispatcher"
    settings = generated_settings().model_copy(update={"service_name": service})
    task_id = str(uuid4())
    with module.local_otlp(tmp_path, role, enabled=True) as capture:
        binding = local_otlp_binding()
        assert binding is not None
        nonce = binding.token
        assert capture.process.pid != os.getpid() and capture.process.poll() is None
        assert os.getpgid(capture.process.pid) == capture.process.pid
        runtime = configure_observability(settings)
        try:
            assert runtime.trace_provider.sampler is ALWAYS_ON
            with runtime.tracer.start_as_current_span(
                "gridcrew.temporal.dispatch.start",
                attributes={"gridcrew.task_id": task_id, "model.prompt": marker},
            ):
                pass
            runtime.request_counter.add(
                1,
                {
                    "http.method": "GET",
                    "http.route": "/api/v1/tasks",
                    "http.response.status_code": 200,
                    "result": "success",
                },
            )
            assert runtime.trace_provider.force_flush(timeout_millis=5000)
            assert runtime.meter_provider.force_flush(timeout_millis=5000)
        finally:
            runtime.shutdown()
    assert capture.process.poll() == 0 and local_otlp_binding() is None
    index = json.loads((capture.directory / "receiver.json").read_text())
    assert index["pid"] == capture.process.pid and index["parent_pid"] == os.getpid()
    assert index["receiver_closed"] and index["receiver_drained"] and index["failed_requests"] == 0
    assert {row["kind"] for row in index["batches"]} == {"traces", "metrics"}
    trace_ids: list[bytes] = []
    metric_names: set[str] = set()
    for row in index["batches"]:
        path = capture.directory / row["file"]
        raw = path.read_bytes()
        assert path.stat().st_mode & 0o777 == 0o600
        assert len(raw) == row["bytes"] and hashlib.sha256(raw).hexdigest() == row["sha256"]
        assert marker.encode() not in raw and nonce.encode() not in raw
        if row["kind"] == "traces":
            request = ExportTraceServiceRequest.FromString(raw)
            for resource in request.resource_spans:
                attrs = {a.key: a.value.string_value for a in resource.resource.attributes}
                assert attrs["service.name"] == service
                for scope in resource.scope_spans:
                    for span in scope.spans:
                        trace_ids.append(span.trace_id)
                        assert any(
                            a.key == "gridcrew.task_id" and a.value.string_value == task_id
                            for a in span.attributes
                        )
        else:
            request_metrics = ExportMetricsServiceRequest.FromString(raw)
            metric_names.update(
                m.name
                for r in request_metrics.resource_metrics
                for s in r.scope_metrics
                for m in s.metrics
            )
    assert trace_ids and all(any(identity) for identity in trace_ids)
    assert {"gridcrew.service.starts", "gridcrew.http.server.requests"} <= metric_names
    assert nonce not in (capture.directory / "receiver.stdout.log").read_text()


def test_owned_receiver_rejects_unbound_rpc_without_recording_the_body(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    tmp_path.chmod(0o700)
    with module.local_otlp(tmp_path, "tool", enabled=True) as capture:
        with grpc.insecure_channel(
            capture.endpoint.removeprefix("http://"), options=(("grpc.enable_http_proxy", 0),)
        ) as channel:
            call = channel.unary_unary(
                "/opentelemetry.proto.collector.trace.v1.TraceService/Export"
            )
            with pytest.raises(grpc.RpcError) as error:
                call(b"\x0a\x00", metadata=(("x-gridcrew-local-telemetry", "0" * 64),), timeout=3)
            assert error.value.code() == grpc.StatusCode.UNAUTHENTICATED
    value = json.loads((capture.directory / "receiver.json").read_text())
    assert value["rejected_requests"] == 1 and value["batches"] == []


def test_body_failure_stops_only_the_actual_owned_receiver_and_preserves_error(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    tmp_path.chmod(0o700)
    original = RuntimeError("synthetic business exception")
    with pytest.raises(RuntimeError) as error:
        with module.local_otlp(tmp_path, "artifact", enabled=True) as capture:
            raise original
    assert error.value is original
    assert capture.process.poll() == 0 and local_otlp_binding() is None
    assert (capture.directory / "receiver.json").exists()


@pytest.mark.parametrize("limit", ["bytes", "batches"])
def test_receiver_capture_limit_returns_failure_and_retains_prior_bytes(
    tmp_path: Path, monkeypatch: Any, limit: str
) -> None:
    tmp_path.chmod(0o700)
    nonce = "a" * 64
    receiver = module.Receiver(tmp_path, nonce, str(uuid4()))
    context = Mock()
    context.invocation_metadata.return_value = [("x-gridcrew-local-telemetry", nonce)]
    context.abort.side_effect = RuntimeError("synthetic RPC rejected")
    raw = b"\x0a\x00"
    monkeypatch.setattr(
        module,
        "MAX_CAPTURE_BYTES" if limit == "bytes" else "MAX_CAPTURE_BATCHES",
        len(raw) if limit == "bytes" else 1,
    )
    try:
        receiver.receive("traces", raw, context)
        with pytest.raises(RuntimeError, match="synthetic RPC rejected"):
            receiver.receive("traces", raw, context)
    finally:
        receiver.close()
    index = json.loads((tmp_path / "receiver.json").read_text())
    assert index["failed_requests"] == 1 and len(index["batches"]) == 1
    assert (tmp_path / index["batches"][0]["file"]).read_bytes() == raw
