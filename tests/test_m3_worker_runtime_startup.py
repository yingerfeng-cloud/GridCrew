"""Actual CLI composition with explicit local counter and SQL identity test ports.

These checks do not supply or verify either provider's production tokenizer,
account, IAM permissions or remote execution readiness.
"""

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthenticationMethod, AuthorizationSubject
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.model_counter_assets import LoadedChatCounters
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.worker_collectors import CollectorPurpose, WorkerCollectorConfigurationError
from gridcrew_config.worker_runtime import WorkerRuntimeConfigurationError
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain import ActorType
from gridcrew_persistence import worker_runtime as common
from gridcrew_persistence.decision_reading import DecisionReadAssets
from gridcrew_persistence.worker_collectors import WorkerCollectorUnavailable
from gridcrew_worker_agent import main as agent
from gridcrew_worker_agent import startup as agent_startup
from gridcrew_worker_artifact import main as artifact
from gridcrew_worker_artifact import startup as artifact_startup
from gridcrew_worker_tool import main as tool
from gridcrew_worker_tool import startup as tool_startup
from pydantic import SecretStr

from scripts.generate_openapi import generated_settings

ROLES = (
    ("agent", agent, agent_startup),
    ("tool", tool, tool_startup),
    ("artifact", artifact, artifact_startup),
)


class CounterPort:
    def count(
        self,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        messages_json: bytes,
    ) -> ModelInputTokenCount:
        raise AssertionError("Startup must not count or send a model input")


def subject(tenant: UUID) -> AuthorizationSubject:
    return AuthorizationSubject(
        uuid4(),
        ActorType.SERVICE,
        AuthenticationMethod.TRUSTED_SYSTEM,
        tenant,
        "startup-test-service",
        uuid4().hex,
        uuid4().hex,
    )


def write_private(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return path


def setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
) -> tuple[
    Any, Mapping[CollectorPurpose, AuthorizationSubject], list[str], LoadedChatCounters, Mock
]:
    tenant = uuid4()
    runtime = write_private(
        tmp_path / "runtime.json",
        {
            "role": role,
            "tenant_id": str(tenant),
            "metering_assets": {"directory": str(tmp_path / "meters"), "checksum": "a" * 64},
        },
    )
    refs = write_private(
        tmp_path / "collectors.json",
        {
            "collectors": [
                {
                    "purpose": p,
                    "tenant_id": str(tenant),
                    "service_identity_id": str(uuid4()),
                    "version": 1,
                }
                for p in ("model", "capability", "delivery")
            ]
        },
    )
    targets = write_private(tmp_path / "targets.json", {"targets": []})
    settings = generated_settings().model_copy(
        update={
            "runtime_profile": "m3",
            "worker_runtime_path": runtime,
            "worker_collectors_path": refs,
            "connector_target_manifest_path": targets,
        }
    )
    subjects: dict[CollectorPurpose, AuthorizationSubject] = {
        "model": subject(tenant),
        "capability": subject(tenant),
        "delivery": subject(tenant),
    }
    events: list[str] = []
    counters = LoadedChatCounters(CounterPort(), HistoricalChatCounters(()), "a" * 64)

    def meters(directory: Path, checksum: str) -> LoadedChatCounters:
        assert directory == tmp_path / "meters" and checksum == "a" * 64
        events.append("local-assets")
        return counters

    monkeypatch.setattr(common, "load_chat_counter_assets", meters)
    engine = Mock(dispose=AsyncMock(side_effect=lambda: events.append("disposed")))
    monkeypatch.setattr(common, "create_database_engine", lambda _: engine)

    async def resolve(*args: Any) -> Mapping[CollectorPurpose, AuthorizationSubject]:
        assert args[0] is engine and args[2] == tenant
        expected = {
            "agent": ("model",),
            "tool": ("model", "capability"),
            "artifact": ("model", "capability", "delivery"),
        }[role]
        assert args[3] == expected
        events.append("current-identities")
        return {p: subjects[p] for p in args[3]}

    monkeypatch.setattr(common, "resolve_worker_collectors", resolve)

    def model_config(path: Path | None) -> ModelGatewaySettings:
        assert path is None
        assert events[-1] == "disposed"
        events.append("agent-only-model-config")
        return ModelGatewaySettings(
            calls_enabled=False,
            paid_calls_authorized=True,
            egress_mode="synthetic_non_sensitive",
            bailian_api_key=SecretStr("offline-primary-port"),
            ark_api_key=SecretStr("offline-backup-port"),
            bailian_price_version="offline-reference-v1",
            ark_price_version="offline-reference-v1",
        )

    monkeypatch.setattr(agent_startup, "load_model_gateway_settings", model_config)
    return settings, subjects, events, counters, engine


@pytest.mark.parametrize("role,module,startup", ROLES)
async def test_configured_entrypoint_builds_real_role_bindings_before_starting_worker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    module: ModuleType,
    startup: ModuleType,
) -> None:
    settings, subjects, events, counters, engine = setup(tmp_path, monkeypatch, role)
    run = AsyncMock()
    monkeypatch.setattr(module, "run_worker", run)
    await module.run_configured_worker(settings)
    run.assert_awaited_once()
    engine.dispose.assert_awaited_once()
    assert run.await_args is not None
    kwargs = run.await_args.kwargs
    binding = kwargs["delivery_bindings" if role == "artifact" else "bindings"]
    assert run.await_args.args == (settings,)
    assert events[:3] == ["local-assets", "current-identities", "disposed"]
    if role == "agent":
        assert binding.collector == subjects["model"]
        assert binding.counter is counters.current and binding.charges is None
        assert not binding.inventory.calls_enabled
        assert kwargs["historical_counters"] is counters.historical
        assert binding.historical_counters is counters.historical
        assert events[-1] == "agent-only-model-config"
    else:
        assert len(events) == 3
        assert binding.collector == subjects["capability" if role == "tool" else "delivery"]
        assert isinstance(binding.decisions, DecisionReadAssets)
        assert binding.decisions.collector == subjects["model"]
        assert binding.decisions.counter is counters.current
        assert binding.decisions.historical_counters is counters.historical
        assert not hasattr(startup, "load_model_gateway_settings")
        if role == "artifact":
            assert binding.capability_collector == subjects["capability"]


async def test_agent_restart_loads_new_inventory_instead_of_reusing_account_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _, _, _, _ = setup(tmp_path, monkeypatch, "agent")
    first = await agent_startup.load_agent_bindings(settings)
    second = await agent_startup.load_agent_bindings(settings)
    assert first.cognition.inventory.binding_id != second.cognition.inventory.binding_id
    assert not first.cognition.inventory.calls_enabled
    assert not second.cognition.inventory.calls_enabled


@pytest.mark.parametrize("enabled", [False, True])
async def test_agent_keeps_the_explicit_call_switch_without_using_or_enabling_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    settings, _, events, _, _ = setup(tmp_path, monkeypatch, "agent")
    actual_loader = cast(
        Callable[[Path | None], ModelGatewaySettings],
        vars(agent_startup)["load_model_gateway_settings"],
    )

    def configured(path: Path | None) -> ModelGatewaySettings:
        value = actual_loader(path)
        return value.model_copy(update={"calls_enabled": enabled})

    monkeypatch.setattr(agent_startup, "load_model_gateway_settings", configured)
    bindings = await agent_startup.load_agent_bindings(settings)
    assert bindings.cognition.inventory.calls_enabled is enabled
    assert events == ["local-assets", "current-identities", "disposed", "agent-only-model-config"]


@pytest.mark.parametrize(
    "error", [OSError("private-path-fixture"), ValueError("private-key-fixture")]
)
async def test_model_environment_load_failure_is_fixed_and_worker_is_not_started(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    settings, _, _, _, engine = setup(tmp_path, monkeypatch, "agent")
    monkeypatch.setattr(agent_startup, "load_model_gateway_settings", Mock(side_effect=error))
    run = AsyncMock()
    monkeypatch.setattr(agent, "run_worker", run)
    with pytest.raises(WorkerRuntimeConfigurationError) as caught:
        await agent.run_configured_worker(settings)
    assert str(caught.value) == "M3 Agent model configuration is unavailable"
    assert caught.value.__suppress_context__
    engine.dispose.assert_awaited_once()
    run.assert_not_awaited()


@pytest.mark.parametrize("role,module,startup", ROLES)
@pytest.mark.parametrize("failure", ["identity", "cancelled"])
async def test_identity_failure_closes_resolver_and_never_reads_model_config_or_starts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    module: ModuleType,
    startup: ModuleType,
    failure: str,
) -> None:
    import asyncio

    settings, _, events, _, engine = setup(tmp_path, monkeypatch, role)
    error = WorkerCollectorUnavailable if failure == "identity" else asyncio.CancelledError
    monkeypatch.setattr(common, "resolve_worker_collectors", AsyncMock(side_effect=error))
    run = AsyncMock()
    monkeypatch.setattr(module, "run_worker", run)
    with pytest.raises(error):
        await module.run_configured_worker(settings)
    engine.dispose.assert_awaited_once()
    assert events == ["local-assets", "disposed"]
    run.assert_not_awaited()


@pytest.mark.parametrize("role,module,startup", ROLES)
@pytest.mark.parametrize("failure", ["runtime", "collectors", "tenant", "assets", "targets"])
async def test_local_missing_or_malformed_assets_fail_before_sql_or_worker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    module: ModuleType,
    startup: ModuleType,
    failure: str,
) -> None:
    settings, _, _, _, _ = setup(tmp_path, monkeypatch, role)
    if failure == "runtime":
        settings.worker_runtime_path = None
    elif failure == "collectors":
        settings.worker_collectors_path = None
    elif failure == "tenant":
        original = json.loads(settings.worker_runtime_path.read_text())
        original["tenant_id"] = str(uuid4())
        write_private(settings.worker_runtime_path, original)
    elif failure == "assets":
        monkeypatch.setattr(
            common, "load_chat_counter_assets", Mock(side_effect=ValueError("missing"))
        )
    else:
        settings.connector_target_manifest_path.write_text("{}")
    sql = Mock(side_effect=AssertionError("Local failures must precede SQL"))
    monkeypatch.setattr(common, "create_database_engine", sql)
    run = AsyncMock()
    monkeypatch.setattr(module, "run_worker", run)
    with pytest.raises((ValueError, WorkerCollectorConfigurationError)):
        await module.run_configured_worker(settings)
    sql.assert_not_called()
    run.assert_not_awaited()


@pytest.mark.parametrize("role,module,startup", ROLES)
async def test_core_entrypoint_preserves_original_startup_without_m3_assets(
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    module: ModuleType,
    startup: ModuleType,
) -> None:
    loader = AsyncMock(side_effect=AssertionError("Core must not load M3"))
    name = {
        "agent": "load_agent_bindings",
        "tool": "load_capability_bindings",
        "artifact": "load_delivery_bindings",
    }[role]
    monkeypatch.setattr(module, name, loader)
    run = AsyncMock()
    monkeypatch.setattr(module, "run_worker", run)
    settings = generated_settings()
    await module.run_configured_worker(settings)
    run.assert_awaited_once_with(settings)
    loader.assert_not_awaited()


@pytest.mark.parametrize("role,module,startup", ROLES)
def test_console_script_dispatches_to_configured_entrypoint(
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    module: ModuleType,
    startup: ModuleType,
) -> None:
    settings = generated_settings()
    monkeypatch.setattr(module, "load_settings", lambda: settings)
    configured = AsyncMock()
    monkeypatch.setattr(module, "run_configured_worker", configured)
    module.run()
    configured.assert_awaited_once_with(settings)
