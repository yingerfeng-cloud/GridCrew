"""Explicit software ports for API preparation; no real Docker, database, OIDC or API proof."""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from scripts import m3_application_support as support
from scripts import serve_m3_application as launcher
from scripts.m3_database_support import ROOT, write_private
from scripts.m3_runtime_resources import owned_resources
from scripts.m3_runtime_support import load_pack
from scripts.prepare_m3_application import prepare
from scripts.prepare_m3_runtime import prepare as prepare_infrastructure
from tests.fixtures.m3_runtime_package import SyntheticDocker, SyntheticSocket


@dataclass
class Prepared:
    pack: support.ApplicationPack
    docker: SyntheticDocker
    resources: Path


@pytest.fixture
def prepared(tmp_path: Path) -> Prepared:
    base = tmp_path.resolve() / "foundation"
    prepare_infrastructure(ROOT, base)
    infrastructure = load_pack(base / "plan.json")
    docker = SyntheticDocker(infrastructure)
    docker.started = True
    resources = base / "synthetic-original-resources.json"
    write_private(resources, json.dumps(owned_resources(docker, infrastructure, ready=True)))
    (base / "start").mkdir(mode=0o700)
    write_private(
        base / "start/result.json",
        json.dumps(
            {
                "status": "failed",
                "plan_checksum": infrastructure.checksum,
                "docker_endpoint": "unix:///synthetic-application-test.sock",
            }
        ),
    )
    output = tmp_path.resolve() / "application"
    prepare(base / "plan.json", resources, output)
    return Prepared(support.load_application(output / "plan.json"), docker, resources)


def forbidden(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("offline phase must not perform service I/O or create a process")


def test_offline_review_loads_only_explicit_original_inputs(
    prepared: Prepared, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original_read = Path.read_text

    def read(path: Path, *args: Any, **kwargs: Any) -> str:
        assert path.name not in {".env", ".env.m3"}
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(launcher, "observe", forbidden)
    monkeypatch.setattr(os, "execve", forbidden)
    monkeypatch.setattr(
        sys, "argv", ["serve_m3_application", "--plan", str(prepared.pack.directory / "plan.json")]
    )
    launcher.main()
    assert "validated offline" in capsys.readouterr().out
    assert not (prepared.pack.directory / "api-process.lock").exists()
    assert not list(prepared.pack.directory.glob("observation-*"))


def test_plan_keeps_original_scope_and_refers_to_credentials_without_copying_them(
    prepared: Prepared,
) -> None:
    pack = prepared.pack
    assert pack.plan["infrastructure_plan_sha256"] == pack.infrastructure.checksum
    assert pack.plan["initialization_source_sha256"] == pack.infrastructure.plan["source_sha256"]
    assert pack.plan["command"][pack.plan["command"].index("--host") + 1] == "127.0.0.1"
    assert "--no-access-log" in pack.plan["command"] and "--workers" in pack.plan["command"]
    assert pack.plan["api_start_may_create_exact_private_bucket"] is True
    assert pack.plan["full_m3_readiness_claimed"] is False
    assert list(pack.directory.iterdir()) == [pack.directory / "plan.json"]
    assert pack.directory.stat().st_mode & 0o777 == 0o700
    assert (pack.directory / "plan.json").stat().st_mode & 0o777 == 0o600
    text = (pack.directory / "plan.json").read_text()
    assert all(
        value not in text and value not in repr(pack)
        for value in pack.infrastructure.private.values()
    )


def test_environment_ignores_ambient_credentials_flags_and_python_configuration(
    prepared: Prepared, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in {
        "GRIDCREW_M3_BAILIAN_API_KEY": "test-provider-key",
        "GRIDCREW_M3_ARK_API_KEY": "test-provider-key",
        "GRIDCREW_M3_CALLS_ENABLED": "true",
        "GRIDCREW_M3_PAID_CALLS_AUTHORIZED": "true",
        "GRIDCREW_RUNTIME_PROFILE": "m3",
        "GRIDCREW_DATABASE_URL": "unrelated",
        "PYTHONSTARTUP": "unreviewed.py",
        "UVICORN_HOST": "unreviewed",
        "OTEL_SDK_DISABLED": "false",
    }.items():
        monkeypatch.setenv(name, value)
    env = support.application_environment(prepared.pack)
    assert env["GRIDCREW_M3_CALLS_ENABLED"] == "false"
    assert env["GRIDCREW_M3_PAID_CALLS_AUTHORIZED"] == "false"
    assert env["GRIDCREW_M3_EGRESS_MODE"] == "deny"
    assert env["GRIDCREW_RUNTIME_PROFILE"] == "core" and env["OTEL_SDK_DISABLED"] == "true"
    assert (
        env["GRIDCREW_DATABASE_URL"] == prepared.pack.infrastructure.host["GRIDCREW_DATABASE_URL"]
    )
    assert env["GRIDCREW_ENV_FILE"] == prepared.pack.plan["api_environment_file"]
    assert "GRIDCREW_MIGRATION_DATABASE_URL" not in env
    assert not {
        "GRIDCREW_M3_BAILIAN_API_KEY",
        "GRIDCREW_M3_ARK_API_KEY",
        "PYTHONSTARTUP",
        "UVICORN_HOST",
    } & set(env)


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", True),
        ("models_enabled", True),
        ("models_enabled", 0),
        ("calibration_enabled", True),
        ("application_workers_started", True),
        ("frontend_started", True),
        ("automatic_funding_enrollment", True),
        ("application_source_sha256", "0" * 64),
        ("application_migration_head", "0000_unreviewed"),
        ("runtime_profile", "m3"),
        ("otlp_export_enabled", True),
        ("api_base_url", "http://unreviewed.invalid"),
        ("docker_endpoint", "tcp://unreviewed.invalid:2375"),
        ("original_resources_sha256", "0" * 64),
        ("unknown_authorization", True),
    ],
)
def test_changed_source_scope_or_endpoint_fails_before_any_io(
    prepared: Prepared, field: str, value: Any
) -> None:
    path = prepared.pack.directory / "plan.json"
    plan = copy.deepcopy(prepared.pack.plan)
    plan[field] = value
    path.write_text(json.dumps(plan))
    with pytest.raises(ValueError):
        support.load_application(path)


def test_arbitrary_command_cannot_be_added_to_a_self_consistent_plan(prepared: Prepared) -> None:
    path = prepared.pack.directory / "plan.json"
    plan = copy.deepcopy(prepared.pack.plan)
    plan["command"] = ["/bin/sh", "-c", "unreviewed"]
    path.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="source, scope"):
        support.load_application(path)


@pytest.mark.parametrize(
    "fault",
    [
        "plan-mode",
        "proof-mode",
        "proof-symlink",
        "plan-hardlink",
        "duplicate-json",
        "implicit-env-file",
    ],
)
def test_private_input_and_json_boundaries(prepared: Prepared, fault: str) -> None:
    path = prepared.pack.directory / "plan.json"
    if fault == "plan-mode":
        path.chmod(0o644)
    elif fault == "proof-mode":
        prepared.resources.chmod(0o644)
    elif fault == "proof-symlink":
        actual = prepared.resources.with_suffix(".original")
        prepared.resources.rename(actual)
        prepared.resources.symlink_to(actual)
    elif fault == "plan-hardlink":
        os.link(path, path.with_suffix(".copy"))
    elif fault == "duplicate-json":
        path.write_text(path.read_text().rstrip()[:-1] + ',"models_enabled":false}')
    else:
        Path(prepared.pack.plan["api_environment_file"]).write_text("unreviewed environment")
    with pytest.raises(ValueError):
        support.load_application(path)


def test_current_application_source_can_change_without_replacing_original_foundation(
    prepared: Prepared, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = prepared.pack.infrastructure.checksum
    monkeypatch.setattr(support, "source_fingerprint", lambda root: "1" * 64)
    with pytest.raises(ValueError, match="source, scope"):
        support.load_application(prepared.pack.directory / "plan.json")
    fresh = prepared.pack.directory.parent / "new-application"
    prepare(Path(prepared.pack.plan["infrastructure_plan"]), prepared.resources, fresh)
    actual = support.load_application(fresh / "plan.json")
    assert actual.infrastructure.checksum == original
    assert actual.plan["application_source_sha256"] == "1" * 64


def test_original_public_infrastructure_changes_require_review(
    prepared: Prepared, monkeypatch: pytest.MonkeyPatch
) -> None:
    public = copy.deepcopy(prepared.pack.infrastructure.plan["supporting_sources"])
    public[next(iter(public))] = "0" * 64
    monkeypatch.setattr(support, "public_sources", lambda root: public)
    with pytest.raises(ValueError, match="support sources"):
        support.load_application(prepared.pack.directory / "plan.json")


def configure_observation(
    prepared: Prepared, monkeypatch: pytest.MonkeyPatch, *, active: bool = True
) -> list[str]:
    events: list[str] = []
    monkeypatch.setattr(shutil, "which", lambda name: "explicit-synthetic-docker-port")
    monkeypatch.setattr(
        launcher, "local_docker_command", lambda binary, endpoint: [binary, "--host", endpoint]
    )
    monkeypatch.setattr(launcher, "Docker", lambda command, directory: prepared.docker)

    async def inspect(pack: Any, subject: str) -> dict[str, Any]:
        events.append("sql-read")
        assert pack is prepared.pack
        assert subject == "33000000-0000-4000-8000-000000000001"
        return {
            "status": "initialized" if active else "initialized_current_scope_unavailable",
            "current_initial_scope_available": active,
            "source": "explicit synthetic SQL port, not real identity proof",
        }

    monkeypatch.setattr(launcher, "inspect_application_database", inspect)
    return events


def test_observation_uses_original_resources_and_sql_without_mutations(
    prepared: Prepared, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = configure_observation(prepared, monkeypatch)
    result = launcher.observe(prepared.pack)
    assert result["status"] == "observed" and events == ["sql-read"]
    assert not any(
        command[0] in {"compose", "wait", "container", "rm"} for command in prepared.docker.calls
    )
    assert result["service_writes_performed"] is False and result["model_calls"] == 0


def test_replaced_native_identity_fails_before_sql(
    prepared: Prepared, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = configure_observation(prepared, monkeypatch)
    prepared.docker.containers["postgres"]["id"] = "a" * 64
    with pytest.raises(RuntimeError, match="identities changed"):
        launcher.observe(prepared.pack)
    assert events == []
    results = list(prepared.pack.directory.glob("observation-*/result.json"))
    assert len(results) == 1 and json.loads(results[0].read_text())["status"] == "failed"


def test_disabled_initial_scope_does_not_launch_an_api(
    prepared: Prepared, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_observation(prepared, monkeypatch, active=False)
    monkeypatch.setattr(os, "execve", forbidden)
    with pytest.raises(RuntimeError, match="not currently available"):
        launcher.serve(prepared.pack)


class ExecObserved(Exception):
    """Explicit process-exec software port; no API process runs in these checks."""


def test_foreground_exec_holds_kernel_lock_and_only_uses_fixed_loopback_argv(
    prepared: Prepared, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl

    configure_observation(prepared, monkeypatch)
    monkeypatch.setattr(launcher, "socket", SyntheticSocket)
    inherited: list[int] = []
    set_inheritable = os.set_inheritable

    def inherit(fd: int, value: bool) -> None:
        assert value is True
        inherited.append(fd)
        set_inheritable(fd, value)

    def exec_port(executable: str, argv: list[str], environment: dict[str, str]) -> None:
        assert argv == prepared.pack.plan["command"] and executable == argv[0]
        assert environment["GRIDCREW_M3_CALLS_ENABLED"] == "false"
        assert len(inherited) == 1 and os.get_inheritable(inherited[0]) is True
        with (prepared.pack.directory / "api-process.lock").open("r+") as second:
            with pytest.raises(BlockingIOError):
                fcntl.flock(second.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        raise ExecObserved

    monkeypatch.setattr(os, "set_inheritable", inherit)
    monkeypatch.setattr(os, "execve", exec_port)
    with pytest.raises(ExecObserved):
        launcher.serve(prepared.pack)
    # An existing lock filename is harmless once the real holder has exited.
    with (prepared.pack.directory / "api-process.lock").open("r+") as second:
        fcntl.flock(second.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_loopback_port_in_use_is_not_claimed_as_an_owned_api(
    prepared: Prepared, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_observation(prepared, monkeypatch)

    class Occupied(SyntheticSocket):
        def bind(self, address: object) -> None:
            raise OSError("explicit synthetic occupied port")

    monkeypatch.setattr(launcher, "socket", Occupied)
    monkeypatch.setattr(os, "execve", forbidden)
    with pytest.raises(OSError, match="occupied port"):
        launcher.serve(prepared.pack)


def test_preparation_sdk_flag_does_not_record_exportable_spans_or_metrics(
    prepared: Prepared, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    monkeypatch.setenv(
        "OTEL_SDK_DISABLED", support.application_environment(prepared.pack)["OTEL_SDK_DISABLED"]
    )
    spans = InMemorySpanExporter()
    traces = TracerProvider(shutdown_on_exit=False)
    traces.add_span_processor(SimpleSpanProcessor(spans))
    reader = InMemoryMetricReader()
    meters = MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
    try:
        with traces.get_tracer("preparation-sdk-check").start_as_current_span("test") as span:
            assert span.is_recording() is False
        meters.get_meter("preparation-sdk-check").create_counter("requests").add(1)
        traces.force_flush()
        assert spans.get_finished_spans() == () and reader.get_metrics_data() is None
    finally:
        traces.shutdown()
        meters.shutdown()


@pytest.mark.parametrize("state", ["exact", "stale", "missing", "multiple", "writable"])
async def test_actual_schema_is_required_before_initial_identity_readback(
    prepared: Prepared, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    expected: str = prepared.pack.plan["application_migration_head"]
    heads: list[str] = {
        "exact": [expected],
        "stale": ["0016_m2_worker_build_scope"],
        "missing": [],
        "multiple": [expected, "unexpected_head"],
        "writable": [expected],
    }[state]
    events: list[str] = []

    class Result:
        def scalars(self) -> Result:
            return self

        def all(self) -> list[str]:
            return heads

    class Connection:
        async def __aenter__(self) -> Connection:
            return self

        async def __aexit__(self, *args: object) -> None:
            pass

        async def scalar(self, statement: Any) -> str:
            assert str(statement) == "SHOW transaction_read_only"
            events.append("read-only-status")
            return "off" if state == "writable" else "on"

        async def execute(self, statement: Any) -> Result:
            assert str(statement) == "SELECT version_num FROM alembic_version"
            events.append("schema-read")
            return Result()

    class Engine:
        def connect(self) -> Connection:
            return Connection()

        async def dispose(self) -> None:
            events.append("disposed")

    async def identity(infrastructure: Any, subject: str) -> dict[str, Any]:
        assert infrastructure is prepared.pack.infrastructure and subject == "synthetic-subject"
        events.append("identity-read")
        return {"source": "explicit SQL fixture port"}

    def engine(url: str, *, connect_args: dict[str, Any]) -> Engine:
        assert url == prepared.pack.infrastructure.host["GRIDCREW_MIGRATION_DATABASE_URL"]
        assert connect_args == {"server_settings": {"default_transaction_read_only": "on"}}
        return Engine()

    monkeypatch.setattr(launcher, "create_async_engine", engine)
    monkeypatch.setattr(launcher, "inspect_initialization", identity)
    if state == "exact":
        assert (await launcher.inspect_application_database(prepared.pack, "synthetic-subject"))[
            "source"
        ] == "explicit SQL fixture port"
        assert events == ["read-only-status", "schema-read", "disposed", "identity-read"]
    elif state == "writable":
        with pytest.raises(RuntimeError, match="read-only"):
            await launcher.inspect_application_database(prepared.pack, "synthetic-subject")
        assert events == ["read-only-status", "disposed"]
    else:
        with pytest.raises(RuntimeError, match="database schema"):
            await launcher.inspect_application_database(prepared.pack, "synthetic-subject")
        assert events == ["read-only-status", "schema-read", "disposed"]
