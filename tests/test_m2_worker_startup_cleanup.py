"""Startup cleanup units; not a claim of real Worker or task execution."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_application.authorization_capture import observe_authorizations
from gridcrew_config import Environment, Settings
from gridcrew_dispatcher import main as dispatcher
from gridcrew_observability.privacy_temporal import ActivityAuthorizationInterceptor
from gridcrew_temporal_workflows.tracing import GridCrewTracingInterceptor
from gridcrew_worker_agent import main as agent
from gridcrew_worker_artifact import main as artifact
from gridcrew_worker_tool import main as tool
from pydantic import SecretStr


def engine_factory(entry: ModuleType, engine: Mock) -> Callable[..., Mock]:
    def create(_configured: Settings, *, observer: object = None) -> Mock:
        if entry is dispatcher:
            assert observer is None
        else:
            assert observer is entry.observe_sql_execution
        return engine

    return create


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
        monkeypatch.setattr(entry, "create_database_engine", engine_factory(entry, engine))
    if entry is artifact:
        monkeypatch.setattr(entry, "S3ObjectStore", lambda _: Mock())
    connect = AsyncMock(side_effect=ConnectionError("unit connect failure"))
    monkeypatch.setattr(entry.Client, "connect", connect)
    with pytest.raises(ConnectionError, match="unit connect failure"):
        await (
            entry.run_dispatcher(_settings())
            if entry is dispatcher
            else entry.run_worker(_settings())
        )
    telemetry.shutdown.assert_called_once()
    interceptors = connect.call_args.kwargs["interceptors"]
    assert len(interceptors) == 1
    assert isinstance(interceptors[0], GridCrewTracingInterceptor)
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
    monkeypatch.setattr(artifact, "create_database_engine", engine_factory(artifact, engine))
    monkeypatch.setattr(
        artifact,
        "S3ObjectStore",
        lambda _: Mock(ensure_bucket=Mock(side_effect=RuntimeError("unit bucket failure"))),
    )
    with pytest.raises(RuntimeError, match="unit bucket failure"):
        await artifact.run_worker(_settings())
    engine.dispose.assert_awaited_once()
    telemetry.shutdown.assert_called_once()


@pytest.mark.parametrize(("enabled", "window"), [(False, False), (True, False), (True, True)])
async def test_agent_optional_cognition_owns_separate_two_slot_poller_and_health_probe(
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    window: bool,
) -> None:
    from typing import Any, cast

    from gridcrew_contracts.employee_publications import PUBLICATION_QUEUE
    from gridcrew_contracts.evaluation_workflow import EVALUATION_QUEUE
    from gridcrew_temporal_workflows.activity_observation import ActivityObservationInterceptor
    from gridcrew_temporal_workflows.constants import AGENT_TASK_QUEUE, TASK_WORKFLOW_TASK_QUEUE
    from gridcrew_temporal_workflows.employee_publication import EmployeePublicationWorkflow
    from gridcrew_temporal_workflows.evaluation import EvaluationWorkflow
    from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
    from gridcrew_worker_agent.cognition import CognitiveActivities
    from temporalio.api.enums.v1 import TaskQueueType

    telemetry = Mock()
    engine = Mock(dispose=AsyncMock())
    database = Mock(check=AsyncMock(return_value=SimpleNamespace(available=True)))
    monkeypatch.setattr(agent, "configure_observability", lambda _: telemetry)
    monkeypatch.setattr(agent, "create_database_engine", engine_factory(agent, engine))
    monkeypatch.setattr(agent, "DatabaseProbe", lambda _: database)
    monkeypatch.setattr(
        agent,
        "evaluation_activities",
        lambda *a, **kw: SimpleNamespace(observe=AsyncMock(), close=AsyncMock(), save=AsyncMock()),
    )
    monkeypatch.setattr(
        agent,
        "employee_publication_activities",
        lambda *a, **kw: SimpleNamespace(publish=AsyncMock()),
    )
    monkeypatch.setattr(agent, "Client", SimpleNamespace(connect=AsyncMock(return_value=Mock())))
    registrations: list[dict[str, Any]] = []
    workers: list[object] = []

    def worker(*args: object, **kwargs: Any) -> object:
        registrations.append(kwargs)
        result = object()
        workers.append(result)
        return result

    monkeypatch.setattr(agent, "Worker", worker)
    probe = AsyncMock(return_value=True)
    monkeypatch.setattr(agent, "probe_owned_pollers", probe)

    async def run(owned: list[object], **kwargs: Any) -> None:
        assert owned == workers
        assert await kwargs["probe"]()

    monkeypatch.setattr(agent, "run_owned_workers", run)
    close_transport = AsyncMock()
    cognition = (
        cast(CognitiveActivities, SimpleNamespace(step=AsyncMock(), aclose=close_transport))
        if enabled
        else None
    )
    capture = ActivityAuthorizationInterceptor(Mock(), observe_authorizations, enabled=True)
    with capture.install() if window else nullcontext():
        await agent.run_worker(_settings(), cognition)
    assert close_transport.await_count == int(enabled)
    assert [entry["task_queue"] for entry in registrations] == [
        AGENT_TASK_QUEUE,
        TASK_WORKFLOW_TASK_QUEUE,
        EVALUATION_QUEUE,
        PUBLICATION_QUEUE,
        *([COGNITIVE_TASK_QUEUE] if enabled else []),
    ]
    assert EvaluationWorkflow in registrations[1]["workflows"]
    assert EmployeePublicationWorkflow in registrations[1]["workflows"]
    assert registrations[2]["task_queue"] == EVALUATION_QUEUE
    assert registrations[2]["max_concurrent_activities"] == 1
    assert registrations[3]["max_concurrent_activities"] == 1
    observations = [entry["interceptors"] for entry in registrations[2:]]
    assert observations and all(
        list(entry["interceptors"][1:])
        == ([capture] if window and entry["task_queue"] == COGNITIVE_TASK_QUEUE else [])
        for entry in registrations[2:]
    )
    observation = observations[0][0]
    assert isinstance(observation, ActivityObservationInterceptor)
    assert all(items[0] is observation for items in observations)
    assert all("interceptors" not in entry for entry in registrations[:2])
    probe.assert_awaited_once()
    assert probe.call_args.args[1] == [
        (AGENT_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
        (TASK_WORKFLOW_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
        (EVALUATION_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
        (PUBLICATION_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
        *([(COGNITIVE_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY)] if enabled else []),
    ]
    if enabled:
        assert registrations[-1]["task_queue"] == COGNITIVE_TASK_QUEUE
        assert registrations[-1]["max_concurrent_activities"] == 2
        assert registrations[-1]["max_concurrent_activity_task_polls"] == 2
        assert probe.call_args.args[1][-1][0] == COGNITIVE_TASK_QUEUE
    telemetry.shutdown.assert_called_once()
    engine.dispose.assert_awaited_once()


async def test_agent_default_evaluation_composition_failure_closes_engine_and_telemetry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    telemetry = Mock()
    engine = Mock(dispose=AsyncMock())
    monkeypatch.setattr(agent, "configure_observability", lambda _: telemetry)
    monkeypatch.setattr(agent, "Client", SimpleNamespace(connect=AsyncMock(return_value=Mock())))
    monkeypatch.setattr(agent, "create_database_engine", engine_factory(agent, engine))
    monkeypatch.setattr(
        agent,
        "evaluation_activities",
        Mock(side_effect=RuntimeError("fixture evaluation composition failure")),
    )
    with pytest.raises(RuntimeError, match="composition failure"):
        await agent.run_worker(_settings())
    engine.dispose.assert_awaited_once()
    telemetry.shutdown.assert_called_once()
