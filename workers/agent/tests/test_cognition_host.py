"""SDK context and bounded error boundary, using explicit local Activity-info doubles."""

import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application import AuthorizationDenied
from gridcrew_application.model_invocation import ModelRepairDeferred
from gridcrew_contracts.cognition import ModelInvocationReference
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
)
from gridcrew_worker_agent.cognition import CognitiveActivities
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_cognition_journal import SoftwareCognitionJournal


def host(monkeypatch: pytest.MonkeyPatch) -> tuple[CognitiveActivities, AsyncMock, SimpleNamespace]:
    info = SimpleNamespace(
        activity_id="cognitive-host-software-step",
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
    return CognitiveActivities(runtime, journal=SoftwareCognitionJournal()), invoke, info


async def test_without_native_activity_never_invokes_gateway() -> None:
    invoke = AsyncMock()
    activity = CognitiveActivities(
        BoundedCognitiveRuntime(SimpleNamespace(invoke=invoke), SimpleNamespace()),
        journal=SoftwareCognitionJournal(),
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


@pytest.mark.parametrize("attempt", [1, 2])
async def test_verified_preclaim_repair_deferral_uses_only_remaining_native_attempt(
    monkeypatch: pytest.MonkeyPatch, attempt: int
) -> None:
    handler, invoke, info = host(monkeypatch)
    info.attempt = attempt
    invoke.side_effect = ModelRepairDeferred("private original response details")
    with pytest.raises(ApplicationError) as caught:
        await handler.step(DecisionFixture().m.request)
    assert caught.value.type == "GridCrewCognitiveRepairDeferred"
    assert caught.value.non_retryable is (attempt == 2)
    assert "private" not in str(caught.value)
    invoke.assert_awaited_once()


async def test_actual_stored_undercount_stops_cognition_without_retry_or_checked_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    activity, invoke, _info = host(monkeypatch)
    f = AgentEvidenceFixture(monkeypatch)
    wire = json.loads(f.body)
    wire["usage"] = {"prompt_tokens": 129, "completion_tokens": 10, "total_tokens": 139}
    f.body = json.dumps(wire).encode()
    receipt_id = await f.capture_receipt()
    invoke.return_value = ModelInvocationReference(
        call_id=f.call.id,
        request_hash=f.prepared.request.request_hash,
        state="candidate",
        receipt_id=receipt_id,
        reason_code="model.semantic_validation_required",
    )
    activity._runtime = BoundedCognitiveRuntime(SimpleNamespace(invoke=invoke), f.producer)
    before = len(f.evidence), len(f.receipts), f.blobs.writes
    with pytest.raises(ApplicationError) as caught:
        await activity.step(f.prepared.request)
    assert caught.value.type == "GridCrewCognitiveRejected" and caught.value.non_retryable
    assert "129" not in str(caught.value) and "input_count" not in str(caught.value)
    invoke.assert_awaited_once_with(f.prepared.request)
    assert before == (len(f.evidence), len(f.receipts), f.blobs.writes)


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


@pytest.mark.parametrize("change", ["valid", "unavailable", "context", "hash", "key"])
async def test_unfunded_inputs_require_exact_prepared_semantics_before_gateway(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    activity, invoke, _info = host(monkeypatch)
    request = DecisionFixture().m.request
    semantic = ModelCallInputs.model_validate(
        request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
    )
    prepared = request
    if change == "context":
        prepared = request.model_copy(
            update={"context": request.context.model_copy(update={"input_digest": "f" * 64})}
        )
    elif change == "hash":
        prepared = request.model_copy(update={"request_hash": "f" * 64})
    elif change == "key":
        prepared = request.model_copy(update={"call_key": "software.wrong"})
    prepare = AsyncMock(return_value=prepared)
    if change != "unavailable":
        activity._preparer = SimpleNamespace(prepare=prepare)
    invoke.return_value = ModelInvocationReference(
        call_id=uuid4(),
        request_hash=request.request_hash,
        state="unknown",
        reason_code="model.reconciliation_required",
    )
    if change == "valid":
        result = await activity.step(semantic)
        assert result.invocation.state == "unknown"
        invoke.assert_awaited_once_with(request)
    else:
        with pytest.raises(ApplicationError) as caught:
            await activity.step(semantic)
        assert caught.value.non_retryable
        invoke.assert_not_awaited()
    if change != "unavailable":
        prepare.assert_awaited_once_with(semantic)
