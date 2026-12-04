"""All three worker entry points pass the SQL-only observer to their owned engine."""

from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_observability.database import observe_sql_execution
from gridcrew_worker_agent import main as agent
from gridcrew_worker_artifact import main as artifact
from gridcrew_worker_tool import main as tool

from scripts.generate_openapi import generated_settings


@pytest.mark.parametrize(
    "module,m3", [(agent, False), (agent, True), (tool, False), (artifact, False)]
)
async def test_owned_engine_receives_observer_and_startup_failure_cleans_telemetry(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType, m3: bool
) -> None:
    runtime = Mock()
    captured: list[Any] = []
    settings = generated_settings()
    if m3:
        settings = settings.model_copy(update={"runtime_profile": "m3"})
        monkeypatch.setattr(module, "load_worker_collectors", lambda _: Mock())
    monkeypatch.setattr(module, "configure_observability", lambda _: runtime)
    monkeypatch.setattr(module.Client, "connect", AsyncMock(return_value=Mock()))

    def create(actual: Any, *, observer: Any = None) -> None:
        assert actual is settings
        captured.append(observer)
        raise RuntimeError("stop before any database connection")

    monkeypatch.setattr(module, "create_database_engine", create)
    with pytest.raises(RuntimeError, match="stop before any database connection"):
        if module is agent:
            await module.run_worker(settings, bindings=Mock() if m3 else None)
        else:
            await module.run_worker(settings)
    assert captured == [observe_sql_execution]
    runtime.shutdown.assert_called_once()
