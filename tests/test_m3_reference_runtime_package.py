"""Offline files and explicit runtime/SQL/Temporal ports; no real model or service acceptance."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, Mock, call
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthenticationMethod, AuthorizationSubject, InvalidMutation
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_calibration import (
    CALIBRATION_QUEUE,
    CALIBRATION_WORKFLOW,
    CalibrationRunResult,
    CalibrationTaskResult,
    CalibrationWire,
    calibration_workflow_id,
)
from gridcrew_domain import ActorType
from gridcrew_model_gateway.calibration import observe_calibration
from gridcrew_worker_agent.reference_cognition import ReferenceCognitiveBindings
from gridcrew_worker_agent.reference_startup import ReferenceAgentStartupBindings
from temporalio.api.taskqueue.v1 import PollerInfo
from temporalio.api.workflowservice.v1 import DescribeTaskQueueResponse
from temporalio.client import WorkflowExecutionStatus

from scripts import m3_calibration_bindings as calibration_bindings
from scripts import m3_reference_runtime_package as package
from scripts import run_m3_reference_runtime as runner
from scripts.m3_calibration_package import CalibrationPackage
from scripts.m3_database_support import write_private
from tests.fixtures.m3_calibration import send
from tests.test_m3_calibration_package import (
    actual_fixture,
)
from tests.test_m3_calibration_package import (
    executor as executor,
)
from tests.test_m3_calibration_package import (
    funding_pack as funding_pack,
)
from tests.test_m3_calibration_package import pack as pack
from tests.test_m3_calibration_package import (
    prepared as prepared,
)
from tests.test_m3_calibration_sending import configured


@pytest.fixture
def runtime_pack(pack: CalibrationPackage, tmp_path: Path) -> package.ReferenceRuntimePackage:
    calibration_pack = pack
    p = calibration_pack.plan
    scope = {
        "tenant_id": p["tenant_id"],
        "organization_id": p["organization_id"],
        "workspace_id": p["workspace_id"],
    }
    targets = tmp_path / "scoped-targets.json"
    write_private(
        targets,
        json.dumps(
            {
                "targets": [
                    {
                        "target_key": "read-documents",
                        "scope": scope,
                        "protocol_profile": "gridcrew.synthetic.documents.http.v1",
                        "binding_id": "gridcrew.m3.synthetic.documents.connector.v1",
                        "endpoint_allowlist": ["http://127.0.0.1:44440"],
                        "request_timeout_seconds": 10,
                    },
                    {
                        "target_key": "publish-documents",
                        "scope": scope,
                        "protocol_profile": "gridcrew.synthetic.document-publication.http.v1",
                        "binding_id": "gridcrew.m3.synthetic.document-publish.connector.v1",
                        "endpoint_allowlist": ["http://127.0.0.1:44441"],
                        "credential_ref": "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
                        "request_timeout_seconds": 10,
                    },
                ]
            }
        ),
    )
    out = tmp_path / "reference-runtime"
    occupied = set(
        calibration_pack.funding.intent.application.infrastructure.plan["ports"].values()
    )
    health_base = next(p for p in range(39101, 65533) if not {p, p + 1, p + 2} & occupied)
    package.prepare(
        calibration_pack.directory / "plan.json", targets, out, health_base_port=health_base
    )
    return package.load(out / "plan.json")


def loaded(
    pack: package.ReferenceRuntimePackage, *, enabled: bool = True
) -> ReferenceAgentStartupBindings:
    refs = pack.calibration.funding.intent.references
    inventory = ModelTargetInventory(
        configured().model_copy(update={"calls_enabled": enabled}), UUID(pack.plan["tenant_id"])
    )
    subject = AuthorizationSubject(
        UUID(refs["collector_principal_id"]),
        ActorType.SERVICE,
        AuthenticationMethod.TRUSTED_SYSTEM,
        inventory.tenant_id,
        "software",
        "software",
        "software",
    )
    return ReferenceAgentStartupBindings(
        ReferenceCognitiveBindings(subject, inventory, cast(Any, Mock())), cast(Any, None)
    )


def test_default_review_never_loads_keys_resolves_identities_or_contacts_services(
    runtime_pack: package.ReferenceRuntimePackage,
    monkeypatch: Any,
    capsys: Any,
) -> None:
    forbidden = Mock(side_effect=AssertionError("offline review must not execute"))
    monkeypatch.setattr(runner, "execute", forbidden)
    monkeypatch.setattr(runner, "load_reference_agent_bindings", forbidden)
    monkeypatch.setattr(runner, "observe_infrastructure", forbidden)
    monkeypatch.setattr(runner, "create_async_engine", forbidden)
    monkeypatch.setattr(
        sys, "argv", ["runtime", "--plan", str(runtime_pack.directory / "plan.json")]
    )
    before = set(runtime_pack.directory.iterdir())
    runner.main()
    assert "reviewed offline" in capsys.readouterr().out
    assert set(runtime_pack.directory.iterdir()) == before
    assert not Path(runtime_pack.calibration.plan["model_environment_reference"]).exists()
    forbidden.assert_not_called()
    assert runtime_pack.plan["budget_limits_cny"] == {
        "total": "500",
        "daily": "100",
        "round": "30",
        "task": "1",
    }
    assert all(
        runtime_pack.plan[k] is False
        for k in (
            "models_enabled",
            "workers_started",
            "provider_credentials_read",
            "runtime_readiness_claimed",
        )
    )


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
def test_execute_defaults_closed_before_any_file_or_external_access(enabled: Any) -> None:
    with pytest.raises(ValueError, match="explicit_prepared_runtime_role"):
        runner.execute(None, "agent", enabled=enabled)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "field,value",
    [
        ("models_enabled", True),
        ("source_sha256", "0" * 64),
        ("bootstrap", {"tasks": 3}),
        ("budget_limits_cny", {"task": "2"}),
        ("funding_enrollment_or_reset_supported", True),
    ],
)
def test_source_scope_and_budget_changes_are_rejected_offline(
    runtime_pack: package.ReferenceRuntimePackage,
    field: str,
    value: Any,
) -> None:
    path = runtime_pack.directory / "plan.json"
    document = json.loads(path.read_text())
    document[field] = value
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError):
        package.load(path)


@pytest.mark.parametrize("role", ["agent", "tool", "artifact"])
def test_role_references_cannot_be_swapped_and_only_agent_can_reference_model_credentials(
    runtime_pack: package.ReferenceRuntimePackage,
    role: str,
) -> None:
    path = runtime_pack.directory / f"{role}-runtime.json"
    document = json.loads(path.read_text())
    assert ("model_env_file" in document) == (role == "agent")
    document["role"] = "api"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError):
        package.load(runtime_pack.directory / "plan.json")


def test_role_settings_keep_original_endpoints_and_ignore_ambient_credentials(
    runtime_pack: package.ReferenceRuntimePackage,
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", "postgresql://unrelated-private-value")
    host = runtime_pack.calibration.funding.intent.application.infrastructure.host
    for role in package.ROLES:
        settings = package.service_settings(runtime_pack, role)
        assert settings.runtime_profile == "m3"
        assert settings.otel_prometheus_metrics_url is None
        assert settings.service_name == (
            "gridcrew-api" if role == "api" else f"gridcrew-worker-{role}"
        )
        assert settings.database_url.get_secret_value() == host["GRIDCREW_DATABASE_URL"]
        assert settings.oidc_issuer == host["GRIDCREW_OIDC_ISSUER"]
        assert settings.api_public_base_url == host["GRIDCREW_API_PUBLIC_BASE_URL"]
        assert settings.connector_target_manifest_path == Path(
            runtime_pack.plan["connector_targets"]
        )
    assert "unrelated-private-value" not in repr(runtime_pack)


def test_bootstrap_uses_two_single_target_tasks_one_shared_inventory_and_original_scope(
    runtime_pack: package.ReferenceRuntimePackage,
) -> None:
    configured_bindings = loaded(runtime_pack)
    plans = runner.bootstrap_plans(runtime_pack, configured_bindings, uuid4())
    assert len(plans) == 2 and sum(len(p.tasks) for p in plans) == 2
    assert sum(p.hold_cny for p in plans) == 2
    assert len({p.run_id for p in plans}) == 2
    assert all(
        p.tasks[0].target.credential_binding_id
        == configured_bindings.cognition.inventory.binding_id
        for p in plans
    )
    assert all(str(p.workspace_id) == runtime_pack.plan["workspace_id"] for p in plans)
    with pytest.raises(ValueError, match="explicit_enabled"):
        runner.bootstrap_plans(runtime_pack, loaded(runtime_pack, enabled=False), uuid4())


@pytest.mark.parametrize("failure", ["none", "first_unknown", "cancelled"])
async def test_agent_starts_only_after_both_receipts_and_never_reloads_or_retries_old_attempt(
    runtime_pack: package.ReferenceRuntimePackage,
    monkeypatch: Any,
    failure: str,
) -> None:
    ref = actual_fixture(runtime_pack.calibration)
    configured_bindings = loaded(runtime_pack)
    collector = configured_bindings.cognition.collector
    executor_subject = replace(collector, principal_id=UUID(ref["principal_id"]))
    engine = Mock(dispose=AsyncMock())
    monkeypatch.setattr(runner, "create_async_engine", lambda *a, **kw: engine)
    monkeypatch.setattr(runner, "prerequisites", AsyncMock(return_value={"missing": []}))
    monkeypatch.setattr(
        calibration_bindings, "bind_services", AsyncMock(return_value=(executor_subject, collector))
    )
    loader = AsyncMock(return_value=configured_bindings)
    monkeypatch.setattr(runner, "load_reference_agent_bindings", loader)
    monkeypatch.setattr(calibration_bindings, "private_store", AsyncMock(return_value=(Mock(), {})))
    monkeypatch.setattr(calibration_bindings, "authorization", lambda _: Mock())
    connections: list[Any] = []
    # The real pre-bootstrap stage has no business M1 capture installed.
    monkeypatch.setattr(runner, "installed_m1_capture", lambda: None)
    connected = Mock()

    async def connect(*a: Any, **kw: Any) -> Any:
        client = SimpleNamespace(identity=kw["identity"], namespace=kw["namespace"])
        connections.append(client)
        return client

    monkeypatch.setattr(runner, "Client", SimpleNamespace(connect=connect))
    monkeypatch.setattr(runner, "require_diagnostic_queue_available", AsyncMock())
    monkeypatch.setattr(
        runner,
        "calibration_runtime",
        lambda **kw: SimpleNamespace(plan=kw["plan"], inventory=kw["inventory"]),
    )
    sequence: list[str] = []

    async def drive(pack: Any, selected: Any, runtime: Any, client: Any) -> UUID:
        assert selected is configured_bindings
        assert runtime.inventory is configured_bindings.cognition.inventory
        sequence.append(runtime.plan.tasks[0].target.target_key)
        if failure == "first_unknown":
            raise InvalidMutation("synthetic first receipt unknown")
        if failure == "cancelled":
            raise asyncio.CancelledError
        return uuid4()

    monkeypatch.setattr(runner, "drive_target", drive)
    worker = AsyncMock()
    monkeypatch.setattr(runner, "prepared_reference_agent_worker", worker)
    if failure == "none":
        await runner.run_agent(
            runtime_pack, mode="calibration", connected_client_observer=connected
        )
        assert len(sequence) == len(connections) == 2
        assert (
            worker.await_args is not None
            and worker.await_args.kwargs["configured"] is configured_bindings
        )
    else:
        with pytest.raises((InvalidMutation, asyncio.CancelledError)):
            await runner.run_agent(
                runtime_pack, mode="calibration", connected_client_observer=connected
            )
        assert len(sequence) == len(connections) == 1
        worker.assert_not_awaited()
    engine.dispose.assert_awaited_once()
    assert connected.call_args_list == [
        call(client.identity, client.namespace) for client in connections
    ]
    with pytest.raises(ValueError, match="read_original_attempt_only"):
        await runner.run_agent(runtime_pack, mode="calibration")
    loader.assert_awaited_once()


@pytest.mark.parametrize("mode", ["business", "model-off"])
async def test_ordinary_agent_start_keeps_original_attempt_and_skips_diagnostics(
    runtime_pack: package.ReferenceRuntimePackage, monkeypatch: Any, mode: runner.AgentMode
) -> None:
    attempt = runtime_pack.directory / "agent-attempt.json"
    write_private(attempt, '{"original_attempt":"unknown"}')
    configured = loaded(runtime_pack)
    loader = AsyncMock(return_value=configured)
    worker = AsyncMock()
    diagnostics = AsyncMock(side_effect=AssertionError("unexpected calibration"))
    monkeypatch.setattr(runner, "load_reference_agent_bindings", loader)
    monkeypatch.setattr(runner, "prepared_reference_agent_worker", worker)
    monkeypatch.setattr(runner, "_calibrated_bindings", diagnostics)
    settings = package.service_settings(runtime_pack, "agent")
    if mode == "business":
        await runner.run_role(runtime_pack, "agent")
    else:

        @asynccontextmanager
        async def scope(value: ReferenceAgentStartupBindings) -> AsyncIterator[None]:
            assert value is configured
            yield
            worker.assert_awaited_once()

        await runner.run_agent(runtime_pack, mode=mode, worker_scope=scope)
    diagnostics.assert_not_awaited()
    loader.assert_awaited_once_with(settings, enabled=True, models_off=mode == "model-off")
    worker.assert_awaited_once_with(settings, configured=configured, enabled=True)
    assert attempt.read_text() == '{"original_attempt":"unknown"}'


async def test_agent_rejects_changed_role_before_loading_model_configuration(
    runtime_pack: package.ReferenceRuntimePackage, monkeypatch: Any
) -> None:
    path = runtime_pack.directory / "agent-runtime.json"
    path.write_text("{}")
    loader = AsyncMock()
    monkeypatch.setattr(runner, "load_reference_agent_bindings", loader)
    with pytest.raises(ValueError):
        await runner.run_agent(runtime_pack)
    loader.assert_not_awaited()


async def test_formal_business_worker_cannot_report_ready_with_model_calls_disabled(
    runtime_pack: package.ReferenceRuntimePackage, monkeypatch: Any
) -> None:
    settings = package.service_settings(runtime_pack, "agent").model_copy(
        update={"m3_formal_first_business_approval": "software-formal-opening"}
    )
    monkeypatch.setattr(runner, "service_settings", Mock(return_value=settings))
    monkeypatch.setattr(
        runner,
        "load_reference_agent_bindings",
        AsyncMock(return_value=loaded(runtime_pack, enabled=False)),
    )
    worker = AsyncMock()
    monkeypatch.setattr(runner, "prepared_reference_agent_worker", worker)
    with pytest.raises(ValueError, match="formal_first_business_requires_enabled_model_calls"):
        await runner.run_agent(runtime_pack)
    worker.assert_not_awaited()


class Context:
    async def __aenter__(self) -> Context:
        return self

    async def __aexit__(self, *a: Any) -> None:
        pass


@pytest.mark.parametrize(
    "mode", ["success", "unknown", "capture_failed", "result_timeout", "calculation_failed"]
)
async def test_target_driver_keeps_original_results_stops_unknown_and_does_not_retry(
    runtime_pack: package.ReferenceRuntimePackage,
    monkeypatch: Any,
    mode: str,
) -> None:
    configured_bindings = loaded(runtime_pack)
    p = runner.bootstrap_plans(runtime_pack, configured_bindings, uuid4())[0]
    sent = send(p)
    body = json.dumps(
        {
            "id": "software",
            "object": "chat.completion",
            "model": p.tasks[0].target.model,
            "usage": {"prompt_tokens": 31, "completion_tokens": 5},
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": '{"ok":true}'},
                }
            ],
        }
    ).encode()
    wire = CalibrationWire(datetime.now(UTC), body, 200, "software-request")
    if mode == "unknown":
        wire = CalibrationWire(datetime.now(UTC), b"", transport_error="timeout")
    observation = observe_calibration(p, sent, wire, str(uuid4()))
    result = CalibrationRunResult(
        run_id=p.run_id,
        results=(
            CalibrationTaskResult(
                task_id=p.tasks[0].task_id,
                observations=(observation,),
                stop_reason=observation.stop_reason,
            ),
        ),
    )
    expected = calibration_workflow_id(p.tenant_id, p.run_id)
    actual = SimpleNamespace(
        id=expected,
        namespace="software",
        workflow_type="GridCrewModelCalibrationWorkflow",
        task_queue=CALIBRATION_QUEUE,
        run_id="software-run",
        status=WorkflowExecutionStatus.COMPLETED,
    )
    actual.workflow_type = CALIBRATION_WORKFLOW
    handle = SimpleNamespace(
        describe=AsyncMock(return_value=actual),
        result=AsyncMock(return_value=result),
        fetch_history=AsyncMock(return_value=SimpleNamespace(to_json=lambda: '{"events":[]}')),
        cancel=AsyncMock(),
    )
    if mode == "result_timeout":
        handle.result.side_effect = TimeoutError
    client = SimpleNamespace(namespace="software", get_workflow_handle=Mock(return_value=handle))
    runtime = SimpleNamespace(
        plan=p,
        worker=lambda _: Context(),
        launch=AsyncMock(return_value=expected),
        store=SimpleNamespace(
            ledger=SimpleNamespace(
                record_test_cost=AsyncMock(
                    return_value=SimpleNamespace(id=uuid4(), state="settled")
                )
            )
        ),
    )
    if mode == "calculation_failed":
        runtime.store.ledger.record_test_cost.side_effect = InvalidMutation(
            "calculation source missing"
        )
    capture = AsyncMock(return_value=uuid4())
    if mode == "capture_failed":
        capture.side_effect = InvalidMutation("synthetic source mismatch")
    monkeypatch.setattr(runner, "prepared_reference_account_access", capture)
    monkeypatch.setattr(runner, "probe_owned_pollers", AsyncMock(return_value=True))
    if mode == "success":
        assert (
            await runner.drive_target(
                runtime_pack, configured_bindings, cast(Any, runtime), cast(Any, client)
            )
            == capture.return_value
        )
        capture.assert_awaited_once()
    else:
        with pytest.raises((ValueError, InvalidMutation, TimeoutError)):
            await runner.drive_target(
                runtime_pack, configured_bindings, cast(Any, runtime), cast(Any, client)
            )
        if mode != "capture_failed":
            capture.assert_not_awaited()
    runtime.launch.assert_awaited_once()
    assert runtime.store.ledger.record_test_cost.await_count == (
        0 if mode in {"unknown", "result_timeout"} else 1
    )
    handle.result.assert_awaited_once()
    assert handle.cancel.await_count == (1 if mode == "result_timeout" else 0)
    if mode != "result_timeout":
        name = "bootstrap-" + p.tasks[0].target.target_key
        assert (runtime_pack.directory / (name + ".result.json")).exists()
        assert (runtime_pack.directory / (name + ".access.json")).exists() == (mode == "success")


@pytest.mark.parametrize("state", ["fresh", "stale", "finished_owned"])
async def test_diagnostic_poller_observation_rejects_other_recent_workers(state: str) -> None:
    poller = PollerInfo(identity="software-other")
    poller.last_access_time.FromDatetime(
        datetime.now(UTC) - (timedelta(minutes=3) if state == "stale" else timedelta())
    )
    describe = AsyncMock(return_value=DescribeTaskQueueResponse(pollers=[poller]))
    client = SimpleNamespace(
        namespace="software", workflow_service=SimpleNamespace(describe_task_queue=describe)
    )
    if state == "fresh":
        with pytest.raises(ValueError, match="another_diagnostic_poller"):
            await runner.require_diagnostic_queue_available(cast(Any, client), set())
    else:
        await runner.require_diagnostic_queue_available(
            cast(Any, client), {"software-other"} if state == "finished_owned" else set()
        )
        assert describe.await_count == 2


@pytest.mark.parametrize("role", ["tool", "artifact"])
async def test_tool_and_artifact_use_their_original_role_entry_without_model_loading(
    runtime_pack: package.ReferenceRuntimePackage,
    monkeypatch: Any,
    role: Any,
) -> None:
    model = AsyncMock(side_effect=AssertionError("read-only roles must not load model credentials"))
    monkeypatch.setattr(runner, "load_reference_agent_bindings", model)
    loader, worker = AsyncMock(return_value=Mock()), AsyncMock()
    monkeypatch.setattr(
        runner,
        "load_reference_capability_bindings"
        if role == "tool"
        else "load_reference_delivery_bindings",
        loader,
    )
    monkeypatch.setattr(runner, "run_tool" if role == "tool" else "run_artifact", worker)
    await runner.run_role(runtime_pack, role)
    assert worker.await_args is not None
    assert (
        worker.await_args.kwargs["bindings" if role == "tool" else "delivery_bindings"]
        is loader.return_value
    )
    model.assert_not_awaited()


@pytest.mark.parametrize("mode", ["success", "port_occupied", "startup_failed"])
async def test_api_binds_original_port_before_creating_app_and_reports_startup_failure(
    runtime_pack: package.ReferenceRuntimePackage,
    monkeypatch: Any,
    mode: str,
) -> None:
    listener = MagicMock()
    listener.__enter__.return_value = listener
    if mode == "port_occupied":
        listener.bind.side_effect = OSError("synthetic port in use")
    monkeypatch.setattr(
        runner,
        "socket",
        SimpleNamespace(
            socket=lambda: listener, SOL_SOCKET=socket.SOL_SOCKET, SO_REUSEADDR=socket.SO_REUSEADDR
        ),
    )
    app = Mock(return_value=Mock())
    monkeypatch.setattr(runner, "prepared_reference_app", app)
    config, server = Mock(), SimpleNamespace(serve=AsyncMock(), started=mode != "startup_failed")
    monkeypatch.setattr(runner, "uvicorn", SimpleNamespace(Config=config, Server=lambda _: server))
    if mode == "success":
        await runner.run_role(runtime_pack, "api")
        assert (
            config.call_args.kwargs["workers"] == 1
            and config.call_args.kwargs["access_log"] is False
        )
    else:
        with pytest.raises((OSError, ValueError)):
            await runner.run_role(runtime_pack, "api")
    if mode == "port_occupied":
        app.assert_not_called()
    else:
        app.assert_called_once()
    listener.setsockopt.assert_called_once_with(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)


def test_role_lock_is_kernel_owned_and_released_without_trusting_a_stale_file(
    runtime_pack: package.ReferenceRuntimePackage,
) -> None:
    with runner.role_lock(runtime_pack, "tool"):
        with pytest.raises(ValueError, match="already_running"):
            with runner.role_lock(runtime_pack, "tool"):
                pass
    with runner.role_lock(runtime_pack, "tool"):
        pass


def test_explicit_role_installs_owned_otlp_before_runtime_and_records_receiver_shutdown(
    runtime_pack: package.ReferenceRuntimePackage,
    monkeypatch: Any,
) -> None:
    from gridcrew_observability import runtime as observation
    from gridcrew_observability.export_binding import local_otlp_binding
    from opentelemetry import metrics, trace

    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    monkeypatch.setattr(observation, "_configure_logging", lambda _: None)
    monkeypatch.setattr(trace, "set_tracer_provider", lambda _: None)
    monkeypatch.setattr(metrics, "set_meter_provider", lambda _: None)
    inspect = Mock()
    monkeypatch.setattr(runner, "observe_infrastructure", inspect)

    async def role(pack: Any, selected: Any, *, agent_mode: runner.AgentMode) -> None:
        assert pack is runtime_pack and selected == "tool" and agent_mode == "business"
        assert local_otlp_binding() is not None
        runtime = observation.configure_observability(package.service_settings(pack, selected))
        try:
            with runtime.tracer.start_as_current_span("gridcrew.temporal.dispatch.start"):
                pass
        finally:
            runtime.shutdown()

    monkeypatch.setattr(runner, "run_role", role)  # Explicit business-role test port.
    runner.execute(runtime_pack, "tool", enabled=True)
    inspect.assert_called_once()
    records = list(runtime_pack.directory.glob("tool-execution-*.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text())
    assert record["status"] == "foreground_role_stopped"
    assert record["m3_acceptance_claimed"] is False
    captured = record["telemetry_capture"]
    assert captured["receiver_exit_code"] == 0
    source = json.loads((Path(captured["directory"]) / "receiver.json").read_text())
    assert source["receiver_drained"] and source["failed_requests"] == 0
    assert {item["kind"] for item in source["batches"]} == {"traces", "metrics"}
    assert local_otlp_binding() is None
