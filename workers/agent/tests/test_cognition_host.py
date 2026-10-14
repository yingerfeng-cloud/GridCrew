"""SDK context and bounded error boundary, using explicit local Activity-info doubles."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application import AuthorizationDenied
from gridcrew_contracts.cognition import ModelInvocationReference
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
)
from gridcrew_worker_agent.cognition import CognitiveActivities
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from tests.fixtures.m3_agent_decisions import DecisionFixture


def host(monkeypatch: pytest.MonkeyPatch) -> tuple[CognitiveActivities, AsyncMock, SimpleNamespace]:
    info = SimpleNamespace(
        is_local=False,
        attempt=1,
        activity_type=COGNITIVE_ACTIVITY_NAME,
        task_queue=COGNITIVE_TASK_QUEUE,
        retry_policy=RetryPolicy(maximum_attempts=2),
        heartbeat_timeout=timedelta(seconds=10),
        start_to_close_timeout=timedelta(seconds=90),
        schedule_to_close_timeout=timedelta(seconds=180),
    )
    monkeypatch.setattr("gridcrew_worker_agent.cognition.activity.in_activity", lambda: True)
    monkeypatch.setattr("gridcrew_worker_agent.cognition.activity.info", lambda: info)
    monkeypatch.setattr("gridcrew_worker_agent.cognition.activity.heartbeat", lambda *args: None)
    invoke = AsyncMock()
    runtime = BoundedCognitiveRuntime(
        SimpleNamespace(invoke=invoke), SimpleNamespace(validate=AsyncMock())
    )
    return CognitiveActivities(runtime), invoke, info


async def test_without_native_activity_never_invokes_gateway() -> None:
    invoke = AsyncMock()
    activity = CognitiveActivities(
        BoundedCognitiveRuntime(SimpleNamespace(invoke=invoke), SimpleNamespace())
    )
    with pytest.raises(ApplicationError) as caught:
        await activity.step(DecisionFixture().m.request)
    assert caught.value.non_retryable
    invoke.assert_not_awaited()


@pytest.mark.parametrize(
    "field,value",
    [
        ("is_local", True),
        ("attempt", 3),
        ("task_queue", "wrong"),
        ("activity_type", "wrong"),
        ("heartbeat_timeout", None),
        ("start_to_close_timeout", timedelta(seconds=91)),
        ("schedule_to_close_timeout", timedelta(seconds=181)),
        ("retry_policy", RetryPolicy(maximum_attempts=0)),
    ],
)
async def test_invalid_remote_activity_limits_reject_before_gateway(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: object,
) -> None:
    activity, invoke, info = host(monkeypatch)
    setattr(info, field, value)
    with pytest.raises(ApplicationError) as caught:
        await activity.step(DecisionFixture().m.request)
    assert caught.value.non_retryable
    invoke.assert_not_awaited()


@pytest.mark.parametrize(
    "error,permanent",
    [
        (AuthorizationDenied("private authorization details"), True),
        (ValueError("private validation details"), True),
        (TimeoutError("private deadline details"), True),
        (RuntimeError("private infrastructure details"), False),
    ],
)
async def test_error_boundary_hides_original_details_and_never_retries_in_process(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    permanent: bool,
) -> None:
    activity, invoke, _info = host(monkeypatch)
    invoke.side_effect = error
    with pytest.raises(ApplicationError) as caught:
        await activity.step(DecisionFixture().m.request)
    assert caught.value.non_retryable is permanent and "private" not in str(caught.value)
    assert invoke.await_count == 1


async def test_missing_local_retry_policy_can_use_service_pending_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    activity, invoke, info = host(monkeypatch)
    info.retry_policy = None
    request = DecisionFixture().m.request
    invoke.return_value = ModelInvocationReference(
        call_id=uuid4(),
        request_hash=request.request_hash,
        state="unknown",
        reason_code="model.reconciliation_required",
    )
    result = await activity.step(request)
    assert result.invocation.state == "unknown" and result.decision is None
