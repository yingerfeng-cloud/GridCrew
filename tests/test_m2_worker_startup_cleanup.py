"""Startup cleanup units; not a claim of real Worker or task execution."""

from __future__ import annotations

from types import ModuleType
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_config import Environment, Settings
from gridcrew_dispatcher import main as dispatcher
from gridcrew_worker_agent import main as agent
from gridcrew_worker_artifact import main as artifact
from gridcrew_worker_tool import main as tool
from pydantic import SecretStr


def _settings() -> Settings:
    return Settings(
        env=Environment.TEST,
        database_url=SecretStr("postgresql+asyncpg://unit/unit"),
        s3_access_key=SecretStr("unit-only"),
        s3_secret_key=SecretStr("unit-only"),
    )


@pytest.mark.parametrize("entry", [agent, tool, artifact, dispatcher])
async def test_temporal_connect_failure_closes_created_resources(
    monkeypatch: pytest.MonkeyPatch, entry: ModuleType
) -> None:
    telemetry = Mock()
    monkeypatch.setattr(entry, "configure_observability", lambda _: telemetry)
    engine = Mock(dispose=AsyncMock())
    if entry is not agent:
        monkeypatch.setattr(entry, "create_database_engine", lambda _: engine)
    if entry is artifact:
        monkeypatch.setattr(entry, "S3ObjectStore", lambda _: Mock())
    monkeypatch.setattr(
        entry.Client,
        "connect",
        AsyncMock(side_effect=ConnectionError("unit connect failure")),
    )
    with pytest.raises(ConnectionError, match="unit connect failure"):
        await (
            entry.run_dispatcher(_settings())
            if entry is dispatcher
            else entry.run_worker(_settings())
        )
    telemetry.shutdown.assert_called_once()
    if entry is not agent:
        engine.dispose.assert_awaited_once()


@pytest.mark.parametrize("entry", [tool, artifact, dispatcher])
async def test_engine_creation_failure_still_closes_telemetry(
    monkeypatch: pytest.MonkeyPatch, entry: ModuleType
) -> None:
    telemetry = Mock()
    monkeypatch.setattr(entry, "configure_observability", lambda _: telemetry)
    monkeypatch.setattr(
        entry, "create_database_engine", Mock(side_effect=RuntimeError("unit engine failure"))
    )
    with pytest.raises(RuntimeError, match="unit engine failure"):
        await (
            entry.run_dispatcher(_settings())
            if entry is dispatcher
            else entry.run_worker(_settings())
        )
    telemetry.shutdown.assert_called_once()


async def test_artifact_startup_bucket_failure_closes_engine_and_telemetry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    telemetry = Mock()
    engine = Mock(dispose=AsyncMock())
    monkeypatch.setattr(artifact, "configure_observability", lambda _: telemetry)
    monkeypatch.setattr(artifact, "create_database_engine", lambda _: engine)
    monkeypatch.setattr(
        artifact,
        "S3ObjectStore",
        lambda _: Mock(ensure_bucket=Mock(side_effect=RuntimeError("unit bucket failure"))),
    )
    with pytest.raises(RuntimeError, match="unit bucket failure"):
        await artifact.run_worker(_settings())
    engine.dispose.assert_awaited_once()
    telemetry.shutdown.assert_called_once()
