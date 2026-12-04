"""One-Run source capture defers only collection; software ports, no native claims."""

import asyncio
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_dispatcher import main as dispatcher
from gridcrew_persistence.evaluation_dispatch_scope import EvaluationDispatchScope
from gridcrew_persistence.sandbox_dispatch_scope import SandboxDispatchScope
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from scripts.generate_openapi import generated_settings


@pytest.mark.parametrize("deferred", [False, True])
async def test_source_capture_defers_only_the_original_evaluation_intent(
    monkeypatch: pytest.MonkeyPatch, deferred: bool
) -> None:
    stop = asyncio.Event()
    scope = EvaluationDispatchScope(uuid4(), uuid4())
    empty = SimpleNamespace(claimed=0, acknowledged=0, retried=0, outcome_unknown=0, rejected=0)
    polls = 0

    async def poll(_worker: str) -> Any:
        nonlocal polls
        polls += 1
        if polls == 2:
            stop.set()
        return empty

    tasks = SimpleNamespace(run_once=poll, reconcile_closed=AsyncMock(return_value=0))
    commands = SimpleNamespace(run_once=AsyncMock(return_value=empty))
    evaluations = SimpleNamespace(run_once=AsyncMock(return_value=empty))
    unrelated = SimpleNamespace(run_once=AsyncMock(side_effect=AssertionError("foreign claim")))
    monkeypatch.setattr(dispatcher, "TemporalDispatchService", lambda *a, **k: tasks)
    monkeypatch.setattr(dispatcher, "TemporalCommandDispatchService", lambda *a, **k: commands)
    monkeypatch.setattr(
        dispatcher, "EvaluationWorkflowDispatchService", lambda *a, **k: evaluations
    )
    for name in (
        "EmployeePublicationDispatchService",
        "ScheduleCreateDispatchService",
        "ScheduleStateDispatchService",
    ):
        monkeypatch.setattr(dispatcher, name, lambda *a, **k: unrelated)
    monkeypatch.setattr(
        Client, "connect", AsyncMock(return_value=SimpleNamespace(namespace="test"))
    )

    async def observe(*_args: object, **_kwargs: object) -> None:
        await stop.wait()

    monkeypatch.setattr(dispatcher, "observe_execution", observe)
    monkeypatch.setattr(dispatcher, "logger", Mock())
    settings = generated_settings().model_copy(
        update={"event_publisher_poll_interval_seconds": 0.001}
    )
    await asyncio.wait_for(
        dispatcher._run_dispatcher(
            settings,
            cast(AsyncEngine, None),
            Mock(),
            stop=stop,
            reference_inputs=True,
            evaluation_scope=scope,
            defer_evaluation=deferred,
        ),
        timeout=2,
    )
    assert polls == commands.run_once.await_count == tasks.reconcile_closed.await_count == 2
    assert evaluations.run_once.await_count == (0 if deferred else 2)
    unrelated.run_once.assert_not_awaited()


@pytest.mark.parametrize(
    "deferred,scope,reference",
    [
        (True, None, True),
        (True, SandboxDispatchScope(uuid4()), True),
        (True, EvaluationDispatchScope(uuid4(), uuid4()), False),
        (1, EvaluationDispatchScope(uuid4(), uuid4()), True),
    ],
)
async def test_deferral_rejects_unscoped_or_ambiguous_mode_before_any_IO(
    monkeypatch: pytest.MonkeyPatch, deferred: Any, scope: Any, reference: bool
) -> None:
    configure = Mock(side_effect=AssertionError("unexpected telemetry/IO"))
    monkeypatch.setattr(dispatcher, "configure_observability", configure)
    with pytest.raises(InvalidMutation):
        await dispatcher.run_dispatcher(
            generated_settings(),
            reference_inputs=reference,
            evaluation_scope=scope,
            defer_evaluation=deferred,
        )
    configure.assert_not_called()
