"""Actual worker boundary with explicit opening-store and SDK heartbeat doubles."""

from typing import cast
from unittest.mock import AsyncMock

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_persistence.task_agent_input_opening import SqlTaskAgentInputOpener
from gridcrew_temporal_workflows.task import DigitalEmployeeTaskWorkflow
from gridcrew_worker_tool.task_agent_input_opening import TaskAgentInputOpenActivities
from temporalio import activity, workflow
from temporalio.exceptions import ApplicationError

from tests.fixtures.m3_task_input_opening import InputOpeningFixture


@pytest.mark.parametrize(
    "failure",
    [None, AuthorizationDenied, InvalidMutation, ModelExecutionProofRejected, RuntimeError],
)
async def test_opening_worker_returns_only_checked_identity_or_bounded_failure(
    monkeypatch: pytest.MonkeyPatch, failure: type[Exception] | None
) -> None:
    f = await InputOpeningFixture().initialize("expected_size_bytes")
    request = f.open_request
    opener = AsyncMock(return_value=request.opened_input())
    if failure is not None:
        opener.side_effect = failure("synthetic-private-input")
    heartbeat: list[object] = []
    monkeypatch.setattr(activity, "heartbeat", heartbeat.append)
    boundary = TaskAgentInputOpenActivities(
        cast(SqlTaskAgentInputOpener, type("Store", (), {"open": opener})())
    )
    if failure is None:
        assert await boundary.open_input(request) == request.opened_input()
        assert len(heartbeat) == 2
    else:
        with pytest.raises(ApplicationError) as caught:
            await boundary.open_input(request)
        assert "synthetic-private" not in str(caught.value)
        assert caught.value.non_retryable == (failure is not RuntimeError)
        assert len(heartbeat) == 1


def test_task_query_cannot_admit_opening_during_another_phase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = DigitalEmployeeTaskWorkflow()
    with pytest.raises(ApplicationError):
        task.agent_input_open_admission()
    state = task._agent_query
    state.input_open_checksum = "a" * 64
    state.input_open_activity_id = "open-input"
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    state.input_open_deadline = datetime.now(UTC) + timedelta(seconds=20)
    state.input_open_generation = 1
    with pytest.raises(ApplicationError):
        task.agent_input_open_admission()
    task._phase = "opening_agent_input"
    monkeypatch.setattr(
        workflow, "info", lambda: SimpleNamespace(get_current_build_id=lambda: "software-build")
    )
    monkeypatch.setattr(workflow, "cancellation_reason", lambda: "user cancellation")
    observed = task.agent_input_open_admission()
    assert observed.request_checksum == state.input_open_checksum and observed.cancel_requested
