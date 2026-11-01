"""Evaluation-only host boundaries, using local lifecycle and connection doubles.

These are software composition tests, not a live evaluation or sealed-window proof.
"""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_application import AuthenticationMethod, AuthorizationSubject, InvalidMutation
from gridcrew_config import Settings
from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_CLOSE,
    EVALUATION_OBSERVE,
    EVALUATION_QUEUE,
    EVALUATION_SAVE,
    EVALUATION_WORKFLOW_QUEUE,
)
from gridcrew_domain import ActorType
from gridcrew_temporal_workflows.evaluation import EvaluationWorkflow
from gridcrew_worker_agent import evaluation_only as host
from opentelemetry import metrics, trace
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio import activity
from temporalio.client import Client


def settings(tmp_path: Path, profile: Literal["core", "m3"] = "m3") -> Settings:
    return Settings(
        runtime_profile=profile,
        database_url=SecretStr("postgresql+asyncpg://localhost/software_no_connect"),
        s3_access_key=SecretStr("software-test-access"),
        s3_secret_key=SecretStr("software-test-secret"),
        worker_collectors_path=tmp_path / "collectors.json",
    )


def collector() -> AuthorizationSubject:
    return AuthorizationSubject(
        uuid4(),
        ActorType.SERVICE,
        AuthenticationMethod.TRUSTED_SYSTEM,
        uuid4(),
        "evaluation-only-software-source",
        "correlation",
        "trace",
    )


def private_manifest(path: Path, subject: AuthorizationSubject) -> None:
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "collectors": [
                    {
                        "purpose": "model",
                        "tenant_id": str(subject.tenant_id),
                        "service_identity_id": str(uuid4()),
                        "version": 1,
                    }
                ],
            }
        )
    )
    path.chmod(0o600)


@pytest.mark.parametrize("enabled,profile", [(False, "m3"), (True, "core"), (1, "m3")])
async def test_requires_explicit_m3_entry_before_any_io(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    enabled: Any,
    profile: Literal["core", "m3"],
) -> None:
    touched = Mock(side_effect=AssertionError("must not load startup references"))
    monkeypatch.setattr(host, "load_worker_collectors", touched)
    with pytest.raises(InvalidMutation, match="explicit M3 host"):
        await host.run_evaluation_only_worker(
            settings(tmp_path, profile),
            collector(),
            SimpleNamespace(collect=AsyncMock()),
            enabled=enabled,
        )
    touched.assert_not_called()


@pytest.mark.parametrize("costs", [None, object(), SimpleNamespace(collect=None)])
async def test_missing_accounting_cannot_be_replaced_with_zero(tmp_path: Path, costs: Any) -> None:
    with pytest.raises(InvalidMutation, match="original closed Task accounting"):
        await host.run_evaluation_only_worker(settings(tmp_path), collector(), costs, enabled=True)


async def test_requires_original_versioned_collector_references(tmp_path: Path) -> None:
    configured = settings(tmp_path).model_copy(update={"worker_collectors_path": None})
    with pytest.raises(InvalidMutation, match="current collector references"):
        await host.run_evaluation_only_worker(
            configured,
            collector(),
            SimpleNamespace(collect=AsyncMock()),
            closure_guard=SimpleNamespace(require_closed=AsyncMock(return_value=None)),
            enabled=True,
        )


async def prepared(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    deny: bool = False,
    run_error: BaseException | None = None,
) -> SimpleNamespace:
    configured, subject = settings(tmp_path), collector()
    private_manifest(cast(Path, configured.worker_collectors_path), subject)
    engine = create_async_engine("postgresql+asyncpg://localhost/software_no_connect")
    dispose = AsyncMock(wraps=engine.dispose)
    monkeypatch.setattr(type(engine), "dispose", dispose)
    observation = SimpleNamespace(
        tracer=trace.get_tracer("evaluation-only-software"),
        meter=metrics.get_meter("evaluation-only-software"),
        shutdown=Mock(),
    )
    monkeypatch.setattr(host, "configure_observability", lambda _: observation)
    monkeypatch.setattr(host, "create_database_engine", lambda *a, **k: engine)
    verify = AsyncMock(side_effect=ValueError("collector unavailable") if deny else None)
    monkeypatch.setattr(host, "verify_worker_collectors", verify)
    connect = AsyncMock(return_value=SimpleNamespace(namespace="default"))
    monkeypatch.setattr(Client, "connect", connect)
    monkeypatch.setattr(host, "safe_temporal_runtime", lambda: None)
    workers: list[SimpleNamespace] = []

    def worker(client: Any, **kwargs: Any) -> SimpleNamespace:
        result = SimpleNamespace(client=client, **kwargs)
        workers.append(result)
        return result

    monkeypatch.setattr(host, "Worker", worker)
    lifecycle = AsyncMock(side_effect=run_error)
    monkeypatch.setattr(host, "run_owned_workers", lifecycle)
    probe = SimpleNamespace(check=AsyncMock(return_value=SimpleNamespace(available=True)))
    monkeypatch.setattr(host, "DatabaseProbe", lambda _: probe)
    pollers = AsyncMock(return_value=True)
    monkeypatch.setattr(host, "probe_owned_pollers", pollers)
    costs = SimpleNamespace(collect=AsyncMock())
    guard = SimpleNamespace(require_closed=AsyncMock(return_value=None))
    return SimpleNamespace(
        settings=configured,
        subject=subject,
        costs=costs,
        guard=guard,
        engine=engine,
        dispose=dispose,
        observation=observation,
        verify=verify,
        connect=connect,
        workers=workers,
        lifecycle=lifecycle,
        probe=probe,
        pollers=pollers,
    )


async def test_current_collector_denial_prevents_temporal_polling_and_closes_resources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = await prepared(tmp_path, monkeypatch, deny=True)
    with pytest.raises(ValueError, match="collector unavailable"):
        await host.run_evaluation_only_worker(
            state.settings,
            state.subject,
            state.costs,
            closure_guard=state.guard,
            enabled=True,
        )
    state.connect.assert_not_awaited()
    assert state.workers == []
    state.dispose.assert_awaited_once()
    state.observation.shutdown.assert_called_once()


async def test_only_evaluation_workflow_and_activities_are_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A provider Key in the parent does not turn on cognition or calibration.
    monkeypatch.setenv("OPENAI_API_KEY", "software-test-key-must-not-be-read")
    state = await prepared(tmp_path, monkeypatch)
    await host.run_evaluation_only_worker(
        state.settings,
        state.subject,
        state.costs,
        closure_guard=state.guard,
        enabled=True,
    )
    assert len(state.workers) == 2
    workflow, execution = state.workers
    assert workflow.task_queue == EVALUATION_WORKFLOW_QUEUE
    assert workflow.workflows == [EvaluationWorkflow]
    assert not hasattr(workflow, "activities")
    assert execution.task_queue == EVALUATION_QUEUE
    assert not hasattr(execution, "workflows")
    assert [activity._Definition.must_from_callable(a).name for a in execution.activities] == [
        EVALUATION_OBSERVE,
        EVALUATION_CLOSE,
        EVALUATION_SAVE,
    ]
    # Real historical-service composition retains the supplied original accounting.
    owner = execution.activities[0].__self__
    assert owner.service.closed_task_costs is state.costs
    assert state.connect.await_args.kwargs["identity"] == "gridcrew.m3.evaluation-only.v1"
    state.costs.collect.assert_not_awaited()
    state.guard.require_closed.assert_awaited_once_with(state.connect.return_value)
    await state.lifecycle.await_args.kwargs["probe"]()
    state.pollers.assert_awaited_once()
    assert len(state.pollers.await_args.args[1]) == 2
    state.dispose.assert_awaited_once()
    state.observation.shutdown.assert_called_once()


async def test_worker_failure_does_not_fall_back_to_business_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = await prepared(tmp_path, monkeypatch, run_error=RuntimeError("owned worker stopped"))
    with pytest.raises(RuntimeError, match="owned worker stopped"):
        await host.run_evaluation_only_worker(
            state.settings,
            state.subject,
            state.costs,
            closure_guard=state.guard,
            enabled=True,
        )
    assert len(state.workers) == 2
    state.dispose.assert_awaited_once()
    state.observation.shutdown.assert_called_once()


@pytest.mark.parametrize("guard", [None, True, {"complete": True}])
async def test_caller_closure_flags_cannot_start_worker(tmp_path: Path, guard: Any) -> None:
    with pytest.raises(InvalidMutation, match="source closure verifier"):
        await host.run_evaluation_only_worker(
            settings(tmp_path),
            collector(),
            SimpleNamespace(collect=AsyncMock()),
            closure_guard=guard,
            enabled=True,
        )


@pytest.mark.parametrize("outcome", [True, {"complete": True}, "passed"])
async def test_closure_verifier_must_not_return_a_pass_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: Any
) -> None:
    state = await prepared(tmp_path, monkeypatch)
    state.guard.require_closed.return_value = outcome
    with pytest.raises(InvalidMutation, match="invalid result"):
        await host.run_evaluation_only_worker(
            state.settings,
            state.subject,
            state.costs,
            closure_guard=state.guard,
            enabled=True,
        )
    assert state.workers == []
    state.lifecycle.assert_not_awaited()
    state.dispose.assert_awaited_once()


async def test_unsealed_business_sources_prevent_any_queue_polling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = await prepared(tmp_path, monkeypatch)
    state.guard.require_closed.side_effect = InvalidMutation("business sources remain open")
    with pytest.raises(InvalidMutation, match="remain open"):
        await host.run_evaluation_only_worker(
            state.settings,
            state.subject,
            state.costs,
            closure_guard=state.guard,
            enabled=True,
        )
    assert state.workers == []
    state.lifecycle.assert_not_awaited()
    state.dispose.assert_awaited_once()
    state.observation.shutdown.assert_called_once()
