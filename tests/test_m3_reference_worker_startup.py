"""Prepared role loading over private temporary references and explicit identity/config ports."""

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.worker_runtime import (
    WorkerRuntimeConfigurationError,
    load_reference_worker_runtime,
    load_worker_runtime,
)
from gridcrew_observability import create_noop_observability
from gridcrew_persistence.worker_runtime import load_reference_worker_runtime_assets
from gridcrew_worker_agent import main as agent_main
from gridcrew_worker_agent import reference_main
from gridcrew_worker_agent import reference_startup as agent
from gridcrew_worker_agent import startup as agent_startup
from gridcrew_worker_artifact import reference_startup as artifact
from gridcrew_worker_tool import reference_startup as tool
from pydantic import SecretStr

from tests.test_m3_worker_runtime_startup import setup

LOADERS = (
    ("agent", agent.load_reference_agent_bindings),
    ("tool", tool.load_reference_capability_bindings),
    ("artifact", artifact.load_reference_delivery_bindings),
)


def prepared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role: str, retained: bool
) -> tuple[Any, Any, list[str], Any, Mock]:
    settings, subjects, events, counters, engine = setup(tmp_path, monkeypatch, role)
    path = settings.worker_runtime_path
    body = json.loads(path.read_text())
    body.update(schema_version=2, input_verification="observed_usage_reference_v2")
    if not retained:
        del body["metering_assets"]
    if role == "agent":
        body["model_env_file"] = str(tmp_path / "explicit-test-model.env")
    path.write_text(json.dumps(body))

    def model_configuration(selected: Path | None) -> ModelGatewaySettings:
        assert role == "agent" and str(selected) == body["model_env_file"]
        assert events[-1] == "disposed"
        events.append("agent-only-model-config")
        return ModelGatewaySettings(
            calls_enabled=False,
            paid_calls_authorized=True,
            egress_mode="synthetic_non_sensitive",
            bailian_api_key=SecretStr("test-primary"),
            ark_api_key=SecretStr("test-backup"),
            bailian_price_version="test-reference-v1",
            ark_price_version="test-reference-v1",
        )

    monkeypatch.setattr(agent_startup, "load_model_gateway_settings", model_configuration)
    return settings, subjects, events, counters, engine


async def test_model_off_uses_current_collector_without_inheriting_provider_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, subjects, _, counters, _ = prepared(tmp_path, monkeypatch, "agent", True)
    monkeypatch.setenv("GRIDCREW_M3_CALLS_ENABLED", "true")
    monkeypatch.setenv("GRIDCREW_M3_PAID_CALLS_AUTHORIZED", "true")
    monkeypatch.setenv("GRIDCREW_M3_EGRESS_MODE", "synthetic_non_sensitive")
    monkeypatch.setenv("GRIDCREW_M3_BAILIAN_API_KEY", "test-only")
    monkeypatch.setenv("GRIDCREW_M3_ARK_API_KEY", "test-only")
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    loader = Mock(side_effect=AssertionError("model-off opened provider configuration"))
    monkeypatch.setattr(agent, "_model_inventory", loader)
    bindings = await agent.load_reference_agent_bindings(settings, enabled=True, models_off=True)
    inventory = bindings.cognition.inventory
    assert bindings.cognition.collector is subjects["model"]
    assert bindings.cognition.legacy_counter is counters.current
    assert not inventory.calls_enabled and not inventory.authorized_configuration
    with pytest.raises(ValueError, match="enabled tenant-bound credential snapshot"):
        inventory.resolve_credential(
            inventory.tenant_id, inventory.primary_target_key, inventory.binding_id
        )
    loader.assert_not_called()


@pytest.mark.parametrize("role,loader", LOADERS)
@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_prepared_startup_defaults_closed_before_any_file_or_identity_access(
    role: str, loader: Any, enabled: Any
) -> None:
    with pytest.raises(WorkerRuntimeConfigurationError, match="disabled"):
        await loader(None, enabled=enabled)
    with pytest.raises(WorkerRuntimeConfigurationError, match="disabled"):
        load_reference_worker_runtime_assets(cast(Any, None), cast(Any, role), enabled=enabled)


@pytest.mark.parametrize("role,loader", LOADERS)
@pytest.mark.parametrize("retained", [False, True])
async def test_explicit_new_role_preserves_optional_original_assets_and_current_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role: str, loader: Any, retained: bool
) -> None:
    settings, subjects, events, counters, engine = prepared(tmp_path, monkeypatch, role, retained)
    bindings = await loader(settings, enabled=True)
    assert events[:1] == (["local-assets"] if retained else ["current-identities"])
    engine.dispose.assert_awaited_once()
    if role == "agent":
        assert bindings.cognition.collector is subjects["model"]
        assert not bindings.cognition.inventory.calls_enabled
        assert (bindings.cognition.legacy_counter is counters.current) == retained
        counter = bindings.cognition.controlled().counter
        assert events[-1] == "agent-only-model-config"
    else:
        source = bindings.decisions
        assert source.collector is subjects["model"]
        assert source.estimated_inputs_enabled and source.estimated_encoder is not None
        assert source.input_estimator is not None
        counter = source.counter
        assert "agent-only-model-config" not in events
    if not retained:
        with pytest.raises(InvalidMutation, match="assets are unavailable"):
            counter.count(None, None, b"[]")
    else:
        assert counter is counters.current


@pytest.mark.parametrize("change", ["old_schema", "wrong_mode", "missing_env", "public_file"])
async def test_invalid_new_references_stop_before_assets_or_identity_queries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    settings, _, events, _, engine = prepared(tmp_path, monkeypatch, "agent", False)
    path = settings.worker_runtime_path
    body = json.loads(path.read_text())
    if change == "old_schema":
        body["schema_version"] = 1
    elif change == "wrong_mode":
        body["input_verification"] = "complete_chat_count_v1"
    elif change == "missing_env":
        del body["model_env_file"]
    path.write_text(json.dumps(body))
    if change == "public_file":
        path.chmod(0o644)
    with pytest.raises(WorkerRuntimeConfigurationError):
        await agent.load_reference_agent_bindings(settings, enabled=True)
    assert not events
    engine.dispose.assert_not_awaited()


def test_original_loader_never_selects_new_manifest_and_reference_loader_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _, events, _, _ = prepared(tmp_path, monkeypatch, "agent", False)
    with pytest.raises(WorkerRuntimeConfigurationError):
        load_worker_runtime(settings.worker_runtime_path, "agent")
    with pytest.raises(WorkerRuntimeConfigurationError, match="disabled"):
        load_reference_worker_runtime(settings.worker_runtime_path, "agent")
    assert not events


def test_registered_role_commands_do_not_select_the_prepared_loaders() -> None:
    for role in ("agent", "tool", "artifact"):
        base = Path(f"workers/{role}/src/gridcrew_worker_{role}")
        for file in ("main.py", "startup.py"):
            tree = ast.parse((base / file).read_text())
            assert not any(
                isinstance(n, ast.ImportFrom)
                and n.module
                and ("reference_startup" in n.module or "reference_evaluation" in n.module)
                for n in ast.walk(tree)
            )


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_prepared_worker_entry_is_closed_before_loading_assets(enabled: Any) -> None:
    with pytest.raises(InvalidMutation, match="disabled"):
        await reference_main.prepared_reference_agent_worker(None, enabled=enabled)  # type: ignore[arg-type]


async def test_prepared_agent_reuses_original_worker_queues_with_one_complete_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, subjects, _, _, engine = prepared(tmp_path, monkeypatch, "agent", False)
    monkeypatch.setattr(
        agent_main, "configure_observability", lambda _: create_noop_observability()
    )
    monkeypatch.setattr(agent_main, "create_database_engine", lambda _, **kw: engine)
    monkeypatch.setattr(agent_main, "verify_worker_collectors", AsyncMock())
    client = SimpleNamespace(namespace="offline-worker")
    monkeypatch.setattr(
        agent_main, "Client", SimpleNamespace(connect=AsyncMock(return_value=client))
    )
    registered: list[dict[str, Any]] = []

    def worker(*args: Any, **kw: Any) -> Mock:
        registered.append(kw)
        return Mock()

    monkeypatch.setattr(agent_main, "Worker", worker)
    run = AsyncMock()
    monkeypatch.setattr(agent_main, "run_owned_workers", run)
    await reference_main.prepared_reference_agent_worker(settings, enabled=True)
    assert len(registered) == 5
    evaluation = registered[2]["activities"][0].__self__
    publication = registered[3]["activities"][0].__self__
    cognition = registered[4]["activities"][0].__self__
    assert evaluation.service.closed_task_costs is cognition.closed_task_costs
    assert cognition.closed_task_costs._ledger is cognition._preparer._counted._ledger
    assert evaluation.service.results._adjudications._allow_usage_based
    assert publication.service._allow_usage_based
    assert cognition._preparer._enabled is True
    assert cognition._preparer._counted._admission is cognition._runtime._decisions._admission
    assert cognition._runtime._decisions._estimated_inputs_enabled
    assert cognition._runtime._decisions._collector is subjects["model"]
    assert not cognition._preparer._counted._targets._inventory.calls_enabled
    run.assert_awaited_once()
