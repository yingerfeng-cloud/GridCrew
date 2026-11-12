"""Native verifier edge cases with explicit SDK doubles; real SDK probes live separately."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import (
    ModelActivityAdmission,
    ModelExecutionBinding,
    ModelExecutionProofRejected,
    ModelNativeRepairDeferred,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
    TemporalModelExecutionVerifier,
)
from gridcrew_temporal_workflows.model_send_window_v2 import RemainingTemporalModelExecutionVerifier
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

from tests.fixtures.m3_model_call_inputs import inputs


def sending_fixture(monkeypatch: pytest.MonkeyPatch) -> "Fixture":
    fixture = Fixture(monkeypatch)
    fixture.request = fixture.request.model_copy(
        update={"deadline": datetime.now(UTC) + timedelta(seconds=300)}
    )
    fixture.state = fixture.state.model_copy(
        update={
            "inputs": ModelCallInputs.model_validate(
                fixture.request.model_dump(
                    exclude={"call_key", "request_hash", "budget_reservation_id"}
                )
            )
        }
    )
    fixture.info.scheduled_time = datetime.now(UTC) - timedelta(seconds=1)
    fixture.info.started_time = datetime.now(UTC) - timedelta(seconds=1)
    return fixture


async def test_send_window_uses_actual_sdk_clocks_after_independent_native_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = sending_fixture(monkeypatch)
    window = await fixture.proof.send_window(fixture.binding, fixture.request)
    assert window.binding == fixture.binding
    assert window.task_id == fixture.request.context.owner_id
    assert window.schedule_deadline == fixture.info.scheduled_time + timedelta(seconds=180)
    assert window.start_deadline == fixture.info.started_time + timedelta(seconds=90)
    assert fixture.events == ["query", "describe"]


@pytest.mark.parametrize("elapsed", [22.365116, 40, 65])
async def test_explicit_v2_uses_remaining_native_time_without_extending_any_deadline(
    monkeypatch: pytest.MonkeyPatch, elapsed: float
) -> None:
    fixture = sending_fixture(monkeypatch)
    fixture.info.scheduled_time = fixture.info.started_time = datetime.now(UTC) - timedelta(
        seconds=elapsed
    )
    with pytest.raises(ModelExecutionProofRejected, match="insufficient_native_send_window"):
        await fixture.proof.send_window(fixture.binding, fixture.request)
    client = fixture.proof._client
    verifier = RemainingTemporalModelExecutionVerifier(client)
    window = await verifier.send_window(fixture.binding, fixture.request)
    assert window.profile == "gridcrew.model.native-send-window.v2"
    assert window.schedule_deadline == fixture.info.scheduled_time + timedelta(seconds=180)
    assert window.start_deadline == fixture.info.started_time + timedelta(seconds=90)
    remaining = window.transport_seconds(fixture.request.deadline, datetime.now(UTC))
    assert 0 < remaining <= min(60, 80 - elapsed)
    assert fixture.events == ["query", "describe", "query", "describe"]


@pytest.mark.parametrize("boundary", ["archive_reserve", "schedule", "request", "future_start"])
async def test_v2_still_rejects_consumed_or_foreign_native_time(
    monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    fixture = sending_fixture(monkeypatch)
    now = datetime.now(UTC)
    if boundary == "archive_reserve":
        fixture.info.scheduled_time = fixture.info.started_time = now - timedelta(seconds=81)
    elif boundary == "schedule":
        fixture.info.scheduled_time = now - timedelta(seconds=175)
    elif boundary == "request":
        fixture.request = fixture.request.model_copy(
            update={"deadline": now - timedelta(seconds=1)}
        )
    else:
        fixture.info.started_time = now + timedelta(seconds=1)
    verifier = RemainingTemporalModelExecutionVerifier(fixture.proof._client)
    with pytest.raises(ModelExecutionProofRejected):
        await verifier.send_window(fixture.binding, fixture.request)


@pytest.mark.parametrize("queued", [159.148, 162.535, 171.699])
async def test_queued_activity_cannot_use_the_later_task_deadline_to_send(
    monkeypatch: pytest.MonkeyPatch,
    queued: float,
) -> None:
    fixture = sending_fixture(monkeypatch)
    fixture.info.scheduled_time = datetime.now(UTC) - timedelta(seconds=175)
    fixture.info.started_time = fixture.info.scheduled_time + timedelta(seconds=queued)
    with pytest.raises(ModelExecutionProofRejected, match="insufficient_native_send_window"):
        await fixture.proof.send_window(fixture.binding, fixture.request)
    assert fixture.events == ["query", "describe"]
    # Capturing an actual return is not a new send and must not require another60 seconds.
    await fixture.proof.native_attempt(fixture.binding, fixture.request)


async def test_window_is_rechecked_after_native_query_consumes_the_send_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = sending_fixture(monkeypatch)
    original = fixture.describe

    async def describe(**kwargs: Any) -> Any:
        fixture.info.scheduled_time = datetime.now(UTC) - timedelta(seconds=175)
        return await original(**kwargs)

    monkeypatch.setattr(fixture, "describe", describe)
    with pytest.raises(ModelExecutionProofRejected, match="insufficient_native_send_window"):
        await fixture.proof.send_window(fixture.binding, fixture.request)


@pytest.mark.parametrize("elapsed", [21, 40, 65])
async def test_only_first_native_attempt_can_defer_an_unclaimed_slow_response_repair(
    monkeypatch: pytest.MonkeyPatch, elapsed: int
) -> None:
    f = sending_fixture(monkeypatch)
    f.info.scheduled_time = f.info.started_time = datetime.now(UTC) - timedelta(seconds=elapsed)
    with pytest.raises(ModelNativeRepairDeferred):
        await f.proof.repair_window(f.binding, f.request)
    assert f.events == ["query", "describe"]
    # Metadata/receipt reuse remains possible without requiring a fresh exchange.
    await f.proof.native_attempt(f.binding, f.request)


@pytest.mark.parametrize("change", ["second_attempt", "schedule_exhausted", "call_deadline"])
async def test_repair_never_refreshes_schedule_deadline_or_native_attempt_limit(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = sending_fixture(monkeypatch)
    f.info.scheduled_time = f.info.started_time = datetime.now(UTC) - timedelta(seconds=40)
    if change == "second_attempt":
        f.info.attempt = 2
        f.pending.attempt = 2
    elif change == "schedule_exhausted":
        f.info.scheduled_time = datetime.now(UTC) - timedelta(seconds=115)
    else:
        f.request = f.request.model_copy(
            update={"deadline": datetime.now(UTC) + timedelta(seconds=50)}
        )
        f.state = f.state.model_copy(
            update={
                "inputs": ModelCallInputs.model_validate(
                    f.request.model_dump(
                        exclude={"call_key", "request_hash", "budget_reservation_id"}
                    )
                )
            }
        )
    with pytest.raises(ModelExecutionProofRejected) as caught:
        await f.proof.repair_window(f.binding, f.request)
    assert not isinstance(caught.value, ModelNativeRepairDeferred)


async def test_fresh_second_native_attempt_can_admit_the_same_structural_repair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = sending_fixture(monkeypatch)
    f.info.scheduled_time = datetime.now(UTC) - timedelta(seconds=40)
    f.info.attempt = f.pending.attempt = 2
    window = await f.proof.repair_window(f.binding, f.request)
    assert window.attempt == 2
    assert window.schedule_deadline == f.info.scheduled_time + timedelta(seconds=180)


class Fixture:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        data = inputs().model_copy(update={"deadline": datetime.now(UTC) + timedelta(minutes=1)})
        self.request = ModelCallRequest(
            **data.model_dump(),
            call_key="software.call",
            request_hash="a" * 64,
            budget_reservation_id=uuid4(),
        )
        self.binding = ModelExecutionBinding(
            namespace="software",
            workflow_id="workflow",
            run_id="run",
            run_generation=1,
            workflow_type="software-model",
            workflow_task_queue="software.workflow",
            workflow_build_id="software-build",
        )
        self.info = SimpleNamespace(
            heartbeat_timeout=timedelta(seconds=10),
            start_to_close_timeout=timedelta(seconds=90),
            schedule_to_close_timeout=timedelta(seconds=180),
            retry_policy=SimpleNamespace(maximum_attempts=2),
            is_local=False,
            task_token=b"software-token",
            attempt=1,
            activity_type=COGNITIVE_ACTIVITY_NAME,
            task_queue=COGNITIVE_TASK_QUEUE,
            namespace="software",
            workflow_namespace="software",
            workflow_id="workflow",
            workflow_run_id="run",
            workflow_type="software-model",
            activity_id="cognitive-step",
        )
        self.cancelled, self.shutdown = False, False
        self.state = ModelActivityAdmission(
            phase="model_step",
            inputs=data,
            activity_id="cognitive-step",
            workflow_build_id="software-build",
            cancel_requested=False,
        )
        self.pending = SimpleNamespace(
            activity_id="cognitive-step",
            activity_type=SimpleNamespace(name=COGNITIVE_ACTIVITY_NAME),
            attempt=1,
            maximum_attempts=2,
            paused=False,
            state=PendingActivityState.PENDING_ACTIVITY_STATE_STARTED,
        )
        self.description = SimpleNamespace(
            namespace="software",
            id="workflow",
            run_id="run",
            workflow_type="software-model",
            task_queue="software.workflow",
            status=WorkflowExecutionStatus.RUNNING,
            raw_description=SimpleNamespace(pending_activities=[self.pending]),
        )
        self.events: list[str] = []
        self.failure: Exception | None = None
        self.proof = TemporalModelExecutionVerifier(cast(Client, self))
        self.namespace = "software"
        monkeypatch.setattr(activity, "in_activity", lambda: True)
        monkeypatch.setattr(activity, "info", lambda: cast(activity.Info, self.info))
        monkeypatch.setattr(activity, "is_cancelled", lambda: self.cancelled)
        monkeypatch.setattr(activity, "is_worker_shutdown", lambda: self.shutdown)

    def get_workflow_handle(self, identity: str, *, run_id: str) -> "Fixture":
        assert identity == "workflow" and run_id == "run"
        return self

    async def query(self, *args: Any, **kwargs: Any) -> ModelActivityAdmission:
        self.events.append("query")
        if self.failure:
            raise self.failure
        return self.state

    async def describe(self, **_: Any) -> Any:
        self.events.append("describe")
        return self.description


async def test_fixed_run_is_queried_then_described_each_time_without_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    for _ in range(2):
        await f.proof.verify(f.binding, f.request)
    assert f.events == ["query", "describe", "query", "describe"]


@pytest.mark.parametrize("attempt", [1, 2])
async def test_return_capture_proof_binds_actual_pending_sdk_attempt_and_full_request(
    monkeypatch: pytest.MonkeyPatch, attempt: int
) -> None:
    f = Fixture(monkeypatch)
    f.info.attempt = f.pending.attempt = attempt
    original = await f.proof.native_attempt(f.binding, f.request)
    assert (original.binding, original.activity_id, original.attempt) == (
        f.binding,
        "cognitive-step",
        attempt,
    )
    assert original.request_checksum == payload_checksum(f.request.model_dump(mode="json"))
    changed = f.request.model_copy(update={"budget_reservation_id": uuid4()})
    assert original.request_checksum != payload_checksum(changed.model_dump(mode="json"))
    assert f.events == ["query", "describe"]


async def test_return_capture_checks_cancellation_again_after_native_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    checks = 0

    def cancelled() -> bool:
        nonlocal checks
        checks += 1
        return checks == 3

    monkeypatch.setattr(activity, "is_cancelled", cancelled)
    with pytest.raises(ModelExecutionProofRejected):
        await f.proof.native_attempt(f.binding, f.request)
    assert checks == 3 and f.events == ["query", "describe"]


@pytest.mark.parametrize(
    "change",
    [
        "outside",
        "local",
        "queue",
        "type",
        "run",
        "namespace",
        "attempt",
        "cancelled",
        "shutdown",
        "heartbeat",
        "start_timeout",
        "schedule_timeout",
        "retry_policy",
    ],
)
async def test_untrusted_or_stale_sdk_context_is_rejected_before_rpc(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = Fixture(monkeypatch)
    if change == "outside":
        monkeypatch.setattr(activity, "in_activity", lambda: False)
    elif change == "local":
        f.info.is_local = True
    elif change == "queue":
        f.info.task_queue = "other"
    elif change == "type":
        f.info.activity_type = "other"
    elif change == "run":
        f.info.workflow_run_id = "other"
    elif change == "namespace":
        f.info.workflow_namespace = "other"
    elif change == "attempt":
        f.info.attempt = 3
    elif change == "cancelled":
        f.cancelled = True
    elif change == "heartbeat":
        f.info.heartbeat_timeout = None
    elif change == "start_timeout":
        f.info.start_to_close_timeout = timedelta(seconds=91)
    elif change == "schedule_timeout":
        f.info.schedule_to_close_timeout = timedelta(seconds=181)
    elif change == "retry_policy":
        f.info.retry_policy.maximum_attempts = 0
    else:
        f.shutdown = True
    with pytest.raises(ModelExecutionProofRejected):
        await f.proof.verify(f.binding, f.request)
    assert not f.events


@pytest.mark.parametrize("change", ["input", "activity", "build", "cancel_flag"])
async def test_native_current_step_must_match_all_request_inputs(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = Fixture(monkeypatch)
    if change == "input":
        raw = f.state.inputs.model_dump()
        raw["context"]["input_digest"] = "f" * 64
        f.state = f.state.model_copy(update={"inputs": ModelCallInputs.model_validate(raw)})
    else:
        key, value = {
            "activity": ("activity_id", "other"),
            "build": ("workflow_build_id", "other"),
            "cancel_flag": ("cancel_requested", True),
        }[change]
        f.state = f.state.model_copy(update={key: value})
    with pytest.raises(ModelExecutionProofRejected):
        await f.proof.verify(f.binding, f.request)
    assert f.events == ["query"]


@pytest.mark.parametrize(
    "change",
    [
        "closed",
        "run",
        "missing_attempt",
        "old_attempt",
        "paused",
        "cancel_pending",
        "unknown_attempt_cap",
    ],
)
async def test_native_description_must_still_show_this_started_attempt(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = Fixture(monkeypatch)
    if change == "closed":
        f.description.status = WorkflowExecutionStatus.CANCELED
    elif change == "run":
        f.description.run_id = "other"
    elif change == "missing_attempt":
        f.description.raw_description.pending_activities = []
    elif change == "old_attempt":
        f.pending.attempt = 2
    elif change == "paused":
        f.pending.paused = True
    elif change == "unknown_attempt_cap":
        f.info.retry_policy = None
        f.pending.maximum_attempts = 0
    else:
        f.pending.state = PendingActivityState.PENDING_ACTIVITY_STATE_CANCEL_REQUESTED
    with pytest.raises(ModelExecutionProofRejected):
        await f.proof.verify(f.binding, f.request)
    assert f.events == ["query", "describe"]


@pytest.mark.parametrize("failure", [TimeoutError, ValueError])
async def test_native_query_timeout_fails_closed_without_details(
    monkeypatch: pytest.MonkeyPatch,
    failure: type[Exception],
) -> None:
    f = Fixture(monkeypatch)
    f.failure = failure("software-sensitive-error-placeholder")
    with pytest.raises(ModelExecutionProofRejected) as result:
        await f.proof.verify(f.binding, f.request)
    assert "software-sensitive" not in str(result.value)


async def test_absent_sdk_policy_requires_a_known_bounded_native_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    f.info.retry_policy = None
    await f.proof.verify(f.binding, f.request)
    assert f.events == ["query", "describe"]


@pytest.mark.parametrize("stage", ["query", "describe"])
@pytest.mark.parametrize(
    "status",
    [
        None,
        RPCStatusCode.UNAVAILABLE,
        RPCStatusCode.DEADLINE_EXCEEDED,
        RPCStatusCode.RESOURCE_EXHAUSTED,
    ],
)
async def test_second_native_attempt_recovers_a_transient_read_without_another_activity(
    monkeypatch: pytest.MonkeyPatch, stage: str, status: RPCStatusCode | None
) -> None:
    f = Fixture(monkeypatch)
    f.info.attempt = f.pending.attempt = 2
    error = TimeoutError("private") if status is None else RPCError("private", status, b"")
    query = AsyncMock(return_value=f.state)
    describe = AsyncMock(return_value=f.description)
    selected = query if stage == "query" else describe
    selected.side_effect = [error, f.state if stage == "query" else f.description]
    monkeypatch.setattr(f, "query", query)
    monkeypatch.setattr(f, "describe", describe)
    await f.proof.verify(f.binding, f.request)
    assert query.await_count == 2
    assert describe.await_count == (1 if stage == "query" else 2)
    assert all(call.kwargs["rpc_timeout"] == timedelta(seconds=2) for call in query.await_args_list)


async def test_repeated_native_read_failure_is_bounded_and_keeps_details_private(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    query = AsyncMock(side_effect=RPCError("private-read-error", RPCStatusCode.UNAVAILABLE, b""))
    monkeypatch.setattr(f, "query", query)
    with pytest.raises(ModelExecutionProofRejected, match="native_unavailable") as failure:
        await f.proof.verify(f.binding, f.request)
    assert query.await_count == 3 and f.events == []
    assert "private" not in str(failure.value)


@pytest.mark.parametrize(
    "status",
    [
        RPCStatusCode.NOT_FOUND,
        RPCStatusCode.PERMISSION_DENIED,
        RPCStatusCode.INVALID_ARGUMENT,
        RPCStatusCode.CANCELLED,
    ],
)
async def test_definitive_native_read_rejection_is_not_repeated(
    monkeypatch: pytest.MonkeyPatch, status: RPCStatusCode
) -> None:
    f = Fixture(monkeypatch)
    query = AsyncMock(side_effect=RPCError("private", status, b""))
    monkeypatch.setattr(f, "query", query)
    with pytest.raises(ModelExecutionProofRejected, match="native_unavailable"):
        await f.proof.verify(f.binding, f.request)
    assert query.await_count == 1 and f.events == []


async def test_recovered_read_cannot_reuse_a_cancelled_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    query = AsyncMock(
        side_effect=[
            RPCError("private", RPCStatusCode.DEADLINE_EXCEEDED, b""),
            f.state.model_copy(update={"cancel_requested": True}),
        ]
    )
    monkeypatch.setattr(f, "query", query)
    with pytest.raises(ModelExecutionProofRejected, match="step_mismatch"):
        await f.proof.verify(f.binding, f.request)
    assert query.await_count == 2 and f.events == []


async def test_describe_is_repeated_after_query_and_stale_attempt_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    f.info.attempt = 2
    f.pending.attempt = 1
    query = AsyncMock(return_value=f.state)
    describe = AsyncMock(
        side_effect=[
            RPCError("private", RPCStatusCode.UNAVAILABLE, b""),
            f.description,
        ]
    )
    monkeypatch.setattr(f, "query", query)
    monkeypatch.setattr(f, "describe", describe)
    with pytest.raises(ModelExecutionProofRejected, match="attempt_not_pending"):
        await f.proof.verify(f.binding, f.request)
    assert query.await_count == describe.await_count == 2


async def test_cancellation_during_read_backoff_prevents_the_next_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gridcrew_temporal_workflows.model_execution as module

    f = Fixture(monkeypatch)
    query = AsyncMock(side_effect=RPCError("private", RPCStatusCode.UNAVAILABLE, b""))
    monkeypatch.setattr(f, "query", query)

    async def cancelled_after_read(_delay: float) -> None:
        f.cancelled = True

    monkeypatch.setattr(module.asyncio, "sleep", cancelled_after_read)
    with pytest.raises(ModelExecutionProofRejected, match="native_context_mismatch"):
        await f.proof.verify(f.binding, f.request)
    assert query.await_count == 1 and f.events == []


async def test_native_read_has_one_total_time_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    import gridcrew_temporal_workflows.model_execution as module

    f = Fixture(monkeypatch)
    blocker = asyncio.Event()
    query = AsyncMock(side_effect=lambda *args, **kwargs: None)

    async def no_reply(*_args: Any, **_kwargs: Any) -> ModelActivityAdmission:
        await blocker.wait()
        return f.state

    query.side_effect = no_reply
    monkeypatch.setattr(f, "query", query)
    monkeypatch.setattr(module, "NATIVE_READ_TIMEOUT_SECONDS", 0.01)
    async with asyncio.timeout(1):
        with pytest.raises(ModelExecutionProofRejected, match="native_unavailable"):
            await f.proof.verify(f.binding, f.request)
    assert query.await_count == 1 and f.events == []
