"""Actual plan host boundaries and configured SDK failure encoding, with an explicit port."""

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_worker_tool.task_agent_activities import TaskAgentPlanActivities
from temporalio import activity
from temporalio.api.failure.v1 import Failure
from temporalio.exceptions import ApplicationError, CancelledError

MARKER = "synthetic-private-plan-host-error"


def host(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TaskAgentPlanActivities, Mock, TaskAgentDecisionRequest, Mock]:
    port = Mock(read=AsyncMock(return_value=Mock()))
    heartbeat = Mock()
    monkeypatch.setattr(activity, "heartbeat", heartbeat)
    monkeypatch.setattr(activity, "info", lambda: SimpleNamespace(activity_id="actual-plan-id"))
    return (
        TaskAgentPlanActivities(cast(SqlTaskAgentPlanReader, port)),
        port,
        cast(TaskAgentDecisionRequest, SimpleNamespace(task_id=uuid4())),
        heartbeat,
    )


async def test_plan_host_forwards_actual_sdk_identity_and_both_heartbeats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, port, request, heartbeat = host(monkeypatch)
    returned = await handler.load_plan(request)
    assert returned is port.read.return_value and heartbeat.call_count == 2
    port.read.assert_awaited_once_with(request, native_activity_id="actual-plan-id")


@pytest.mark.parametrize("phase", ["start", "read", "finish"])
@pytest.mark.parametrize("permanent", [False, True])
async def test_actual_failure_encoding_omits_private_heartbeat_and_source_errors(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
    permanent: bool,
) -> None:
    handler, port, request, heartbeat = host(monkeypatch)
    error = InvalidMutation(MARKER) if permanent else RuntimeError(MARKER)
    if phase == "read":
        port.read.side_effect = error
    else:
        heartbeat.side_effect = [error] if phase == "start" else [None, error]
    with pytest.raises(ApplicationError) as observed:
        await handler.load_plan(request)
    failure = Failure()
    await DATA_CONVERTER.encode_failure(observed.value, failure)
    assert not failure.HasField("cause") and MARKER.encode() not in failure.SerializeToString()
    assert observed.value.non_retryable is permanent
    if phase == "start":
        port.read.assert_not_awaited()


@pytest.mark.parametrize("phase", ["start", "read", "finish"])
@pytest.mark.parametrize("kind", ["async", "temporal"])
async def test_both_cancellation_objects_are_preserved_without_error_mapping(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
    kind: str,
) -> None:
    handler, port, request, heartbeat = host(monkeypatch)
    error = asyncio.CancelledError() if kind == "async" else CancelledError()
    if phase == "read":
        port.read.side_effect = error
    else:
        heartbeat.side_effect = [error] if phase == "start" else [None, error]
    with pytest.raises(type(error)) as observed:
        await handler.load_plan(request)
    assert observed.value is error
