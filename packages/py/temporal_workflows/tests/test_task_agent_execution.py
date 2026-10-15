"""Adversarial native plan checks with SDK doubles; actual Task probes run separately."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentPlanAdmission, task_plan_request_checksum
from gridcrew_temporal_workflows.constants import (
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import LOAD_PLAN, PLAN_ADMISSION_QUERY
from gridcrew_temporal_workflows.task_agent_execution import TemporalTaskAgentPlanVerifier
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition

from tests.fixtures.m3_model_call_inputs import inputs
from tests.fixtures.m3_task_plan import plan_request


class Fixture:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.request = plan_request(inputs())
        self.binding = ModelExecutionBinding(
            namespace="software",
            workflow_id="task",
            run_id="run",
            run_generation=1,
            workflow_type=TASK_WORKFLOW_NAME,
            workflow_task_queue=TASK_WORKFLOW_TASK_QUEUE,
            workflow_build_id="software-build",
        )
        self.info = SimpleNamespace(
            is_local=False,
            task_token=b"synthetic",
            attempt=1,
            activity_type=LOAD_PLAN,
            activity_id="plan",
            task_queue=TASK_CONTROL_TASK_QUEUE,
            namespace="software",
            workflow_namespace="software",
            workflow_id="task",
            workflow_run_id="run",
            workflow_type=TASK_WORKFLOW_NAME,
            heartbeat_timeout=timedelta(seconds=5),
            start_to_close_timeout=timedelta(seconds=10),
            schedule_to_close_timeout=timedelta(seconds=30),
            retry_policy=SimpleNamespace(maximum_attempts=3),
        )
        self.state = TaskAgentPlanAdmission(
            request_checksum=task_plan_request_checksum(self.request),
            activity_id="plan",
            workflow_build_id="software-build",
            run_generation=1,
            cancel_requested=False,
            deadline=datetime.now(UTC) + timedelta(minutes=1),
        )
        self.pending = SimpleNamespace(
            activity_id="plan",
            activity_type=SimpleNamespace(name=LOAD_PLAN),
            attempt=1,
            maximum_attempts=3,
            paused=False,
            state=PendingActivityState.PENDING_ACTIVITY_STATE_STARTED,
        )
        self.description = SimpleNamespace(
            namespace="software",
            id="task",
            run_id="run",
            workflow_type=TASK_WORKFLOW_NAME,
            task_queue=TASK_WORKFLOW_TASK_QUEUE,
            status=WorkflowExecutionStatus.RUNNING,
            raw_description=SimpleNamespace(pending_activities=[self.pending]),
        )
        self.namespace, self.cancelled, self.shutdown = "software", False, False
        self.events: list[str] = []
        self.query_failure: Exception | None = None
        self.cancel_on_describe = False
        self.verifier = TemporalTaskAgentPlanVerifier(cast(Client, self))
        monkeypatch.setattr(activity, "in_activity", lambda: True)
        monkeypatch.setattr(activity, "info", lambda: cast(activity.Info, self.info))
        monkeypatch.setattr(activity, "is_cancelled", lambda: self.cancelled)
        monkeypatch.setattr(activity, "is_worker_shutdown", lambda: self.shutdown)

    def get_workflow_handle(self, identity: str, *, run_id: str) -> "Fixture":
        assert (identity, run_id) == ("task", "run")
        return self

    async def query(self, name: str, **kwargs: Any) -> TaskAgentPlanAdmission:
        assert name == PLAN_ADMISSION_QUERY
        assert kwargs["reject_condition"] == QueryRejectCondition.NOT_OPEN
        self.events.append("query")
        if self.query_failure:
            raise self.query_failure
        return self.state

    async def describe(self, **_: Any) -> Any:
        self.events.append("describe")
        self.cancelled = self.cancel_on_describe
        return self.description


async def test_each_read_uses_fixed_run_query_then_native_pending_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    for _ in range(2):
        await f.verifier.verify(f.binding, f.request)
    assert f.events == ["query", "describe", "query", "describe"]


@pytest.mark.parametrize(
    "change",
    [
        "outside",
        "local",
        "queue",
        "type",
        "run",
        "namespace",
        "workflow",
        "attempt",
        "cancel",
        "shutdown",
        "heartbeat",
        "start_timeout",
        "schedule_timeout",
        "retry",
    ],
)
async def test_native_context_cannot_impersonate_plan_read(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = Fixture(monkeypatch)
    if change == "outside":
        monkeypatch.setattr(activity, "in_activity", lambda: False)
    elif change == "cancel":
        f.cancelled = True
    elif change == "shutdown":
        f.shutdown = True
    elif change == "workflow":
        f.binding = f.binding.model_copy(update={"workflow_type": "other"})
    elif change == "retry":
        f.info.retry_policy.maximum_attempts = 0
    else:
        field, value = {
            "local": ("is_local", True),
            "queue": ("task_queue", "other"),
            "type": ("activity_type", "other"),
            "run": ("workflow_run_id", "old"),
            "namespace": ("workflow_namespace", "other"),
            "attempt": ("attempt", 4),
            "heartbeat": ("heartbeat_timeout", None),
            "start_timeout": ("start_to_close_timeout", timedelta(seconds=11)),
            "schedule_timeout": ("schedule_to_close_timeout", timedelta(seconds=31)),
        }[change]
        setattr(f.info, field, value)
    with pytest.raises(ModelExecutionProofRejected):
        await f.verifier.verify(f.binding, f.request)
    assert not f.events


@pytest.mark.parametrize(
    "change", ["request", "activity", "build", "generation", "cancel", "deadline"]
)
async def test_native_query_requires_exact_current_decision_and_deadline(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = Fixture(monkeypatch)
    field, value = {
        "request": ("request_checksum", "f" * 64),
        "activity": ("activity_id", "old"),
        "build": ("workflow_build_id", "other"),
        "generation": ("run_generation", 2),
        "cancel": ("cancel_requested", True),
        "deadline": ("deadline", datetime.now(UTC) - timedelta(seconds=1)),
    }[change]
    f.state = f.state.model_copy(update={field: value})
    with pytest.raises(ModelExecutionProofRejected):
        await f.verifier.verify(f.binding, f.request)
    assert f.events == ["query"]


@pytest.mark.parametrize(
    "change",
    ["closed", "run", "missing", "duplicate", "attempt", "type", "cap", "paused", "cancel"],
)
async def test_native_describe_must_show_one_current_started_attempt(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = Fixture(monkeypatch)
    if change == "closed":
        f.description.status = WorkflowExecutionStatus.COMPLETED
    elif change == "run":
        f.description.run_id = "old"
    elif change in {"missing", "duplicate"}:
        f.description.raw_description.pending_activities = (
            [] if change == "missing" else [f.pending, f.pending]
        )
    elif change == "type":
        f.pending.activity_type.name = "other"
    elif change == "attempt":
        f.pending.attempt = 2
    elif change == "cap":
        f.pending.maximum_attempts = 0
    elif change == "paused":
        f.pending.paused = True
    else:
        f.pending.state = PendingActivityState.PENDING_ACTIVITY_STATE_CANCEL_REQUESTED
    with pytest.raises(ModelExecutionProofRejected):
        await f.verifier.verify(f.binding, f.request)
    assert f.events == ["query", "describe"]


@pytest.mark.parametrize("failure", [TimeoutError, ValueError])
async def test_unavailable_native_query_exposes_only_bounded_reason(
    monkeypatch: pytest.MonkeyPatch,
    failure: type[Exception],
) -> None:
    f = Fixture(monkeypatch)
    f.query_failure = failure("synthetic-private-data")
    with pytest.raises(ModelExecutionProofRejected) as caught:
        await f.verifier.verify(f.binding, f.request)
    assert "private-data" not in str(caught.value)


async def test_cancel_during_describe_cannot_return_stale_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    f.cancel_on_describe = True
    with pytest.raises(ModelExecutionProofRejected):
        await f.verifier.verify(f.binding, f.request)
