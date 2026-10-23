"""Native verifier edge cases with explicit SDK doubles; real SDK probes live separately."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import (
    ModelActivityAdmission,
    ModelExecutionBinding,
    ModelExecutionProofRejected,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
    TemporalModelExecutionVerifier,
)
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus

from tests.fixtures.m3_model_call_inputs import inputs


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
