"""Real CLI/private-loader rejection without a deployed complete-chat backend.

The reused bundle contains declared software fixture assets, not either vendor's
tokenizer or framing evidence. No backend is injected: the production registry
must reject it before any service, telemetry, credential loader or Worker starts.
"""

import json
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_application import model_counter_assets
from gridcrew_application.model_counter_assets import ChatCounterAssetError
from gridcrew_config import model_gateway
from gridcrew_persistence import worker_runtime
from gridcrew_worker_agent import factory as agent_factory
from gridcrew_worker_agent import main as agent
from gridcrew_worker_agent import startup as agent_startup
from gridcrew_worker_artifact import delivery_factory
from gridcrew_worker_artifact import main as artifact
from gridcrew_worker_tool import capability_factory
from gridcrew_worker_tool import main as tool

from scripts.generate_openapi import generated_settings
from tests.test_m3_model_counter_assets import _Bundle
from tests.test_m3_model_counter_assets import bundle as bundle


def _private_json(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return path


@pytest.mark.parametrize("role,module", [("agent", agent), ("tool", tool), ("artifact", artifact)])
def test_console_with_real_private_bundle_rejects_default_unsupported_backend_before_initialization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundle: _Bundle,
    role: str,
    module: ModuleType,
) -> None:
    tenant = uuid4()
    runtime = _private_json(
        tmp_path / "runtime.json",
        {
            "schema_version": 1,
            "tenant_id": str(tenant),
            "role": role,
            "metering_assets": {
                "directory": str(bundle.directory),
                "checksum": bundle.seal(),
            },
        },
    )
    collectors = _private_json(
        tmp_path / "collectors.json",
        {
            "schema_version": 1,
            "collectors": [
                {
                    "purpose": purpose,
                    "tenant_id": str(tenant),
                    "service_identity_id": str(uuid4()),
                    "version": 1,
                }
                for purpose in ("model", "capability", "delivery")
            ],
        },
    )
    targets = _private_json(tmp_path / "targets.json", {"targets": []})
    settings = generated_settings().model_copy(
        update={
            "runtime_profile": "m3",
            "worker_runtime_path": runtime,
            "worker_collectors_path": collectors,
            "connector_target_manifest_path": targets,
        }
    )
    monkeypatch.setattr(module, "load_settings", lambda: settings)

    sql = Mock(side_effect=AssertionError("Unsupported assets must precede SQL initialization"))
    telemetry = Mock(side_effect=AssertionError("Unsupported assets must precede telemetry"))
    temporal = AsyncMock(side_effect=AssertionError("Unsupported assets must precede Temporal"))
    storage = Mock(side_effect=AssertionError("Unsupported assets must precede object storage"))
    model_env = Mock(
        side_effect=AssertionError("Unsupported assets must precede model environment")
    )
    workers = Mock(
        side_effect=AssertionError("Unsupported assets must precede Worker construction")
    )
    monkeypatch.setattr(worker_runtime, "create_database_engine", sql)
    monkeypatch.setattr(module, "create_database_engine", sql)
    monkeypatch.setattr(module, "configure_observability", telemetry)
    monkeypatch.setattr(module.Client, "connect", temporal)
    monkeypatch.setattr(module, "Worker", workers)
    for owner in (agent_factory, capability_factory, delivery_factory, artifact):
        monkeypatch.setattr(owner, "S3ObjectStore", storage)
    monkeypatch.setattr(agent_startup, "load_model_gateway_settings", model_env)
    monkeypatch.setattr(model_gateway, "load_model_gateway_settings", model_env)

    # Exercise the installed default registry and the actual manifest/resource
    # readers. The separate bundle suite verifies the same declared software
    # envelope with explicitly injected test code; no such injection occurs here.
    assert not model_counter_assets._COMPILED_IMPLEMENTATIONS
    assert (
        vars(worker_runtime)["load_chat_counter_assets"]
        is model_counter_assets.load_chat_counter_assets
    )
    with pytest.raises(ChatCounterAssetError) as error:
        module.run()
    assert str(error.value) == "Complete-chat counter backend is unsupported"
    assert str(bundle.directory) not in str(error.value)
    assert error.value.__cause__ is None
    for observed in (sql, telemetry, temporal, storage, model_env, workers):
        observed.assert_not_called()
