"""Software-only package, identity, storage and runner ports; no real model/runtime acceptance."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2 as httpx
import pytest
from gridcrew_application import AuthenticationMethod, AuthorizationSubject
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_contracts.model_calibration import (
    CALIBRATION_QUEUE,
    CALIBRATION_WORKFLOW,
    CalibrationRunResult,
    CalibrationTaskResult,
    calibration_workflow_id,
)
from gridcrew_domain import ActorType
from gridcrew_model_gateway.calibration import encode_calibration_payload
from gridcrew_worker_agent.model_calibration import CalibrationRuntime
from temporalio.client import Client

from scripts import m3_calibration_bindings as bindings
from scripts import m3_calibration_package as package
from scripts import m3_funding_continuity as funding
from scripts import m3_funding_database as funding_database
from scripts import run_m3_calibration as runner
from scripts.m3_application_support import private_json
from scripts.m3_database_support import write_private
from scripts.m3_executor_preparation import CLIENT_ID, ExecutorPreparation
from scripts.m3_executor_provisioning_support import prepare as prepare_executor
from tests.test_m3_executor_preparation import executor as executor
from tests.test_m3_executor_preparation import forbidden
from tests.test_m3_executor_preparation import prepared as prepared
from tests.test_m3_funding_continuity import FundingPort


@pytest.fixture
def funding_pack(
    executor: ExecutorPreparation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> funding.FundingPack:
    monkeypatch.setattr(
        funding, "CANONICAL_ANCHOR", tmp_path / "canonical" / "original.source.json"
    )
    directory = tmp_path / "funding"
    funding.prepare(executor.directory / "plan.json", directory)
    return funding.load(directory / "plan.json")


@pytest.fixture
def pack(funding_pack: funding.FundingPack, tmp_path: Path) -> package.CalibrationPackage:
    five = tmp_path / "five"
    prepare_executor(funding_pack.intent.directory / "plan.json", five)
    output = tmp_path / "calibration"
    package.prepare(
        funding_pack.directory / "plan.json",
        five / "plan.json",
        tmp_path / "explicit-model.env",
        output,
    )
    return package.load(output / "plan.json")


def actual_fixture(pack: package.CalibrationPackage) -> dict[str, Any]:
    """Explicit fake server IDs, only under the per-test temporary directory."""
    value = {
        "kind": "m3_actual_calibration_executor_reference",
        "plan_checksum": pack.plan["historical_executor_plan_sha256"],
        "tenant_id": pack.plan["tenant_id"],
        "organization_id": pack.plan["organization_id"],
        "service_identity_id": str(uuid4()),
        "service_identity_version": 1,
        "principal_id": str(uuid4()),
        "external_subject": str(uuid4()),
        "client_id": CLIENT_ID,
        "client_uuid": str(uuid4()),
        "credential_reference": pack.executor_plan["credential_reference"],
        "policy_id": str(uuid4()),
        "policy_version": 1,
        "role_id": str(uuid4()),
        "role_version": 1,
        "role_assignment_id": str(uuid4()),
        "role_assignment_version": 1,
        "funding_enrolled": False,
        "model_run_ready": False,
    }
    write_private(Path(pack.plan["executor_reference"]), json.dumps(value))
    return value


def settings_fixture(pack: package.CalibrationPackage) -> ModelGatewaySettings:
    path = Path(pack.plan["model_environment_reference"])
    lines = {
        "PAID_CALLS_AUTHORIZED": "true",
        "EGRESS_MODE": "synthetic_non_sensitive",
        "CALLS_ENABLED": "false",
        "BAILIAN_API_KEY": uuid4().hex,
        "ARK_API_KEY": uuid4().hex,
        "BAILIAN_PRICE_VERSION": "bailian-cn-flash-reference-20261012-v1",
        "ARK_PRICE_VERSION": "ark-cn-lite-standard-reference-20261012-v1",
    }
    write_private(path, "\n".join("GRIDCREW_M3_" + k + "=" + v for k, v in lines.items()) + "\n")
    return package.model_settings(path)


def test_default_scope_has_no_credentials_tasks_worker_or_ledger_io(
    pack: package.CalibrationPackage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)
    monkeypatch.setattr(runner, "execute", forbidden)
    monkeypatch.setattr(runner, "model_settings", forbidden)
    monkeypatch.setattr(sys, "argv", ["calibration", "--plan", str(pack.directory / "plan.json")])
    runner.main()
    assert "reviewed offline" in capsys.readouterr().out
    assert [p.name for p in pack.directory.iterdir()] == ["plan.json"]
    assert pack.plan["registered_task_ids"] == [] and pack.plan["actual_runtime_binding_id"] is None
    assert not Path(pack.plan["model_environment_reference"]).exists()
    assert not funding.CANONICAL_ANCHOR.parent.exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("request_limit", 9),
        ("task_limit", 3),
        ("run_hold_limit_cny", "3.00000000"),
        ("models_enabled", True),
        ("funding_enrollment_enabled", True),
        ("workers_started", True),
        ("schema_version", True),
        ("registered_task_ids", [str(uuid4())]),
        ("source_sha256", "0" * 64),
        ("model_environment_reference", "relative.env"),
        ("unknown_approval", True),
    ],
)
def test_scope_or_source_changes_stop_before_io(
    pack: package.CalibrationPackage, field: str, value: Any
) -> None:
    path = pack.directory / "plan.json"
    data = copy.deepcopy(pack.plan)
    data[field] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        package.load(path)


@pytest.mark.parametrize(
    "field,value",
    [
        ("service_identity_version", True),
        ("principal_id", "requester"),
        ("plan_checksum", "0" * 64),
        ("model_run_ready", True),
        ("credential_reference", "file:///unreviewed"),
    ],
)
def test_actual_executor_reference_cannot_upgrade_or_replace_identity(
    pack: package.CalibrationPackage, field: str, value: Any
) -> None:
    reference = actual_fixture(pack)
    reference[field] = (
        pack.funding.intent.references["requester_principal_id"] if value == "requester" else value
    )
    Path(pack.plan["executor_reference"]).write_text(json.dumps(reference))
    with pytest.raises(ValueError):
        package.executor_reference(pack)


def test_explicit_file_wins_over_ambient_model_and_service_flags(
    pack: package.CalibrationPackage, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key, value in {
        "GRIDCREW_M3_CALLS_ENABLED": "true",
        "GRIDCREW_M3_BAILIAN_API_KEY": "different-ambient-value",
        "GRIDCREW_M3_TOTAL_BUDGET": "1",
        "GRIDCREW_DATABASE_URL": "unreviewed",
        "GRIDCREW_S3_BUCKET": "unreviewed",
        "GRIDCREW_TEMPORAL_NAMESPACE": "unreviewed",
    }.items():
        monkeypatch.setenv(key, value)
    settings = settings_fixture(pack)
    assert settings.calls_enabled is False and settings.total_budget == 500
    service = package.service_settings(pack)
    host = pack.funding.intent.application.infrastructure.host
    assert service.database_url.get_secret_value() == host["GRIDCREW_DATABASE_URL"]
    assert (
        service.s3_bucket == host["GRIDCREW_S3_BUCKET"]
        and service.temporal_namespace == host["GRIDCREW_TEMPORAL_NAMESPACE"]
    )


def test_diagnostic_configuration_rejects_disabled_provider_before_materialization(
    pack: package.CalibrationPackage,
) -> None:
    settings_fixture(pack)
    path = Path(pack.plan["model_environment_reference"])
    with path.open("a") as stream:
        stream.write("\nGRIDCREW_M3_ALLOWED_PROVIDERS=openai\n")
    with pytest.raises(ValueError, match="provider disabled"):
        package.model_settings(path)


def test_materialization_uses_new_snapshot_without_opening_normal_calls_or_registering_tasks(
    pack: package.CalibrationPackage,
) -> None:
    reference = actual_fixture(pack)
    settings = settings_fixture(pack)
    first = package.materialize(pack, package.executor_reference(pack), settings)
    second = package.materialize(pack, reference, settings)
    assert (
        first.inventory.binding_id != second.inventory.binding_id
        and first.plan.checksum != second.plan.checksum
    )
    assert first.plan.run_id == second.plan.run_id == UUID(pack.plan["run_request_id"])
    assert (
        first.plan.hold_cny == 2
        and len(first.plan.tasks) == 2
        and first.inventory.calls_enabled is False
    )
    assert all(
        t.employee_release_id == UUID(pack.funding.intent.references["associated_release"]["id"])
        for t in first.plan.tasks
    )
    assert all(
        t.target.credential_binding_id == first.inventory.binding_id for t in first.plan.tasks
    )
    assert not (pack.directory / "run-plan.json").exists()
    raw = first.plan.model_dump_json()
    assert settings.bailian_api_key is not None and settings.ark_api_key is not None
    assert (
        settings.bailian_api_key.get_secret_value() not in raw
        and settings.ark_api_key.get_secret_value() not in raw
    )


async def test_missing_real_prerequisites_are_observed_without_loading_provider_keys(
    pack: package.CalibrationPackage, monkeypatch: pytest.MonkeyPatch
) -> None:
    port = FundingPort(pack.funding.intent)

    async def store(*args: Any, **kwargs: Any) -> Any:
        return object(), {"software_only": True}

    monkeypatch.setattr(funding_database, "observe", port.observe)
    monkeypatch.setattr(bindings, "private_store", store)
    monkeypatch.setattr(runner, "model_settings", forbidden)
    result = await runner.prerequisites(pack, transport=httpx.MockTransport(port.handle))
    assert set(result["missing"]) == {
        "original_funding_enrollment",
        "canonical_original_funding_source",
        "actual_independent_executor_reference",
    }
    assert result["provider_credentials_read"] is False and result["model_run_ready"] is False
    assert port.posts == 0 and not funding.CANONICAL_ANCHOR.parent.exists()
    assert [p.name for p in pack.directory.iterdir()] == ["plan.json"]


async def test_existing_materialization_prevents_restart_before_prerequisites_or_credentials(
    pack: package.CalibrationPackage, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_private(pack.directory / "run-plan.json", "{}")
    monkeypatch.setattr(runner, "prerequisites", forbidden)
    monkeypatch.setattr(runner, "model_settings", forbidden)
    monkeypatch.setattr(runner, "calibration_runtime", forbidden)
    with pytest.raises(package.CalibrationPackageStopped, match="no_credential_reload_or_resend"):
        await runner.run_package(pack)


@dataclass
class NativePort:
    value: package.MaterializedCalibration
    result_failure: bool = False
    cancellation_failure: bool = False
    namespace: str = "software-calibration-namespace"
    identity: str = "software-calibration-identity"
    run_id: str = field(default_factory=lambda: str(uuid4()))
    events: list[str] = field(default_factory=list)

    def get_workflow_handle(self, *args: Any, **kwargs: Any) -> NativePort:
        return self

    async def describe(self, **kwargs: Any) -> Any:
        return SimpleNamespace(
            id=calibration_workflow_id(self.value.plan.tenant_id, self.value.plan.run_id),
            run_id=self.run_id,
            namespace=self.namespace,
            workflow_type=CALIBRATION_WORKFLOW,
            task_queue=CALIBRATION_QUEUE,
        )

    async def result(self, **kwargs: Any) -> CalibrationRunResult:
        self.events.append("result")
        if self.result_failure:
            raise RuntimeError("synthetic secret not archived")
        return CalibrationRunResult(
            run_id=self.value.plan.run_id,
            results=tuple(
                CalibrationTaskResult(task_id=t.task_id, stop_reason="framing_unverified")
                for t in self.value.plan.tasks
            ),
        )

    async def cancel(self, **kwargs: Any) -> None:
        self.events.append("cancel")
        if self.cancellation_failure:
            raise RuntimeError("synthetic secret not archived")

    async def fetch_history(self, **kwargs: Any) -> Any:
        return SimpleNamespace(to_json=lambda: json.dumps({"events": []}))


@dataclass
class RuntimePort:
    native: NativePort
    launches: int = 0

    def worker(self, *args: Any, **kwargs: Any) -> RuntimePort:
        return self

    async def __aenter__(self) -> RuntimePort:
        self.native.events.append("worker-enter")
        return self

    async def __aexit__(self, *args: Any) -> None:
        self.native.events.append("worker-exit")

    async def launch(self, *args: Any, **kwargs: Any) -> str:
        self.launches += 1
        self.native.events.append("launch")
        return calibration_workflow_id(
            self.native.value.plan.tenant_id, self.native.value.plan.run_id
        )


@pytest.mark.parametrize(
    "ready,failed,cancel_failed",
    [(True, False, False), (False, False, False), (True, True, False), (True, True, True)],
)
async def test_owned_poller_and_original_native_result_or_unknown_stop(
    pack: package.CalibrationPackage,
    monkeypatch: pytest.MonkeyPatch,
    ready: bool,
    failed: bool,
    cancel_failed: bool,
) -> None:
    reference = actual_fixture(pack)
    value = package.materialize(pack, reference, settings_fixture(pack))
    runner.persist_materialization(pack, value)
    native = NativePort(value, result_failure=failed, cancellation_failure=cancel_failed)
    runtime = RuntimePort(native)

    async def poll(*args: Any, **kwargs: Any) -> bool:
        native.events.append("poll")
        return ready

    monkeypatch.setattr(runner, "probe_owned_pollers", poll)
    if ready and not failed:
        result = await runner.drive(
            pack, value, cast(CalibrationRuntime, runtime), cast(Client, native)
        )
        assert (
            result["status"] == "calibration_observed_unverified"
            and result["actual_cost_status"] == "unknown"
        )
        assert (
            result["observations"] == 0
            and result["holds_released"] is False
            and result["m3_qualification_issued"] is False
        )
        assert (pack.directory / "parent-history.json").is_file()
    else:
        with pytest.raises((package.CalibrationPackageStopped, RuntimeError)):
            await runner.drive(pack, value, cast(CalibrationRuntime, runtime), cast(Client, native))
    assert native.events[0] == "worker-enter" and native.events[-1] == "worker-exit"
    assert runtime.launches == int(ready)
    assert (pack.directory / "start-attempt.json").exists() == ready
    if ready:
        assert native.events.index("poll") < native.events.index("launch")
    if failed:
        assert "cancel" in native.events
    assert all("synthetic secret" not in p.read_text() for p in pack.directory.glob("*.json"))
    if cancel_failed:
        assert len(list(pack.directory.glob("cancellation-unknown-*.json"))) == 1


def test_materialization_and_kernel_lock_do_not_allow_parallel_replacement(
    pack: package.CalibrationPackage,
) -> None:
    reference = actual_fixture(pack)
    value = package.materialize(pack, reference, settings_fixture(pack))
    runner.persist_materialization(pack, value)
    original = (pack.directory / "run-plan.json").read_bytes()
    with pytest.raises(package.CalibrationPackageStopped, match="already_exists"):
        runner.persist_materialization(pack, value)
    assert (pack.directory / "run-plan.json").read_bytes() == original
    with (
        runner.process_lock(pack),
        pytest.raises(package.CalibrationPackageStopped, match="already_active"),
        runner.process_lock(pack),
    ):
        pass


def test_safe_failed_execution_does_not_render_native_exception_or_enable_runtime(
    pack: package.CalibrationPackage, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("synthetic secret never archive")

    monkeypatch.setattr(runner, "observe_infrastructure", fail)
    with pytest.raises(RuntimeError):
        runner.execute(pack, mode="inspect")
    path = next(pack.directory.glob("execution-*.json"))
    assert "synthetic secret" not in path.read_text() and private_json(path)["status"] == "failed"
    assert not (pack.directory / "process.lock").exists()
    assert not (pack.directory / "run-plan.json").exists()


async def test_incomplete_run_stops_before_engine_key_loader_or_worker(
    pack: package.CalibrationPackage, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def incomplete(*args: Any, **kwargs: Any) -> Any:
        return {"missing": ["actual_independent_executor_reference"]}

    monkeypatch.setattr(runner, "prerequisites", incomplete)
    monkeypatch.setattr(runner, "model_settings", forbidden)
    monkeypatch.setattr(runner, "create_async_engine", forbidden)
    monkeypatch.setattr(runner, "calibration_runtime", forbidden)
    with pytest.raises(package.CalibrationPackageStopped, match="prerequisites_incomplete"):
        await runner.run_package(pack)
    assert [p.name for p in pack.directory.iterdir()] == ["plan.json"]


@pytest.mark.parametrize("anonymous_status", [403, 200])
async def test_private_bucket_probe_is_read_only_and_rejects_public_access(
    pack: package.CalibrationPackage, monkeypatch: pytest.MonkeyPatch, anonymous_status: int
) -> None:
    store = object()
    monkeypatch.setattr(bindings, "S3ObjectStore", lambda settings: store)
    monkeypatch.setattr(
        bindings,
        "ObjectStoreProbe",
        lambda value: SimpleNamespace(check=lambda: SimpleNamespace(available=True)),
    )
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(anonymous_status, content=b"")

    if anonymous_status == 403:
        actual, result = await bindings.private_store(pack, transport=httpx.MockTransport(handle))
        assert actual is store and result["bucket_created"] is False
    else:
        with pytest.raises(package.CalibrationPackageStopped, match="anonymous_boundary_changed"):
            await bindings.private_store(pack, transport=httpx.MockTransport(handle))
    assert (
        len(requests) == 1
        and requests[0].method == "GET"
        and "authorization" not in requests[0].headers
    )


async def test_explicit_composition_uses_production_factory_and_closed_inventory(
    pack: package.CalibrationPackage, monkeypatch: pytest.MonkeyPatch
) -> None:
    reference = actual_fixture(pack)
    configured = settings_fixture(pack)
    port = FundingPort(pack.funding.intent)
    port.enroll()
    with funding.source_lock():
        funding.source_anchor(pack.funding, port.snapshot, create=True)
    events = []

    class Engine:
        async def dispose(self) -> None:
            events.append("engine-disposed")

    class Session:
        async def __aenter__(self) -> Session:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

    class Authority:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def require(self, session: Any, plan: Any) -> None:
            events.append("current-iam")

    async def complete(*args: Any, **kwargs: Any) -> Any:
        return {"missing": []}

    async def services(*args: Any, **kwargs: Any) -> Any:
        def subject(principal: str) -> AuthorizationSubject:
            return AuthorizationSubject(
                UUID(principal),
                ActorType.SERVICE,
                AuthenticationMethod.TRUSTED_SYSTEM,
                UUID(pack.plan["tenant_id"]),
                "software-only",
                uuid4().hex,
                uuid4().hex,
            )

        return subject(reference["principal_id"]), subject(
            pack.funding.intent.references["collector_principal_id"]
        )

    async def connect(*args: Any, **kwargs: Any) -> Any:
        assert kwargs["identity"].endswith(UUID(pack.plan["run_request_id"]).hex)
        assert "data_converter" in kwargs
        events.append("native-client-connected")
        return SimpleNamespace(namespace="software-only")

    async def store(*args: Any, **kwargs: Any) -> Any:
        return object(), {}

    async def drive(*args: Any, **kwargs: Any) -> Any:
        value, runtime = args[1], args[2]
        assert isinstance(runtime, CalibrationRuntime) and runtime.plan == value.plan
        runtime.switch.require(
            value.plan.run_id, value.plan.checksum, value.plan.created_at, value.plan.expires_at
        )
        assert runtime.store.encoder is encode_calibration_payload
        assert value.inventory.calls_enabled is False
        assert (pack.directory / "run-plan.json").is_file()
        events.append("explicit-drive")
        return {"status": "calibration_observed_unverified", "actual_cost_status": "unknown"}

    monkeypatch.setattr(runner, "prerequisites", complete)
    monkeypatch.setattr(runner, "create_async_engine", lambda *args, **kwargs: Engine())
    monkeypatch.setattr(bindings, "bind_services", services)
    monkeypatch.setattr(bindings, "authorization", lambda engine: object())
    monkeypatch.setattr(Client, "connect", connect)
    monkeypatch.setattr(runner, "async_sessionmaker", lambda *args, **kwargs: Session)
    monkeypatch.setattr(runner, "CalibrationAuthority", Authority)
    monkeypatch.setattr(bindings, "private_store", store)
    monkeypatch.setattr(funding_database, "observe", port.observe)
    monkeypatch.setattr(runner, "drive", drive)
    # Keep calibration_runtime itself real: it validates the actual compiled encoder,
    # bound snapshot, private credentials, default transport and original SQL components.
    result = await runner.run_package(pack)
    assert result["status"] == "calibration_observed_unverified"
    assert events == ["native-client-connected", "current-iam", "explicit-drive", "engine-disposed"]
    assert configured.calls_enabled is False and port.posts == 0
    monkeypatch.setattr(runner, "model_settings", forbidden)
    with pytest.raises(package.CalibrationPackageStopped, match="no_credential_reload"):
        await runner.run_package(pack)
