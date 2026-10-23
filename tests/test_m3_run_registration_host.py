"""Real continuation Activity error boundaries with explicit SDK/SQL/history ports."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from gridcrew_persistence import SqlTemporalDispatchStore
from gridcrew_worker_tool.task_runs import TaskRunActivities
from temporalio.client import Client
from temporalio.exceptions import ApplicationError, CancelledError

MARKER = "synthetic-private-run-registration-host-failure"


def request() -> TaskWorkflowInput:
    return TaskWorkflowInput(
        tenant_id=uuid4(),
        task_id=uuid4(),
        correlation_id="synthetic",
        trace_id="a" * 32,
        agent_continuation=TaskAgentContinuation(
            run_generation=2,
            parent_run_id="synthetic-parent",
            preparation_operation_id=uuid4(),
            preparation_checksum="b" * 64,
            input_revision=2,
            input_digest="c" * 64,
            deadline=datetime(2026, 10, 23, tzinfo=UTC) + timedelta(hours=1),
        ),
    )


class Port:
    def __init__(
        self, value: TaskWorkflowInput, phase: str | None = None, error: BaseException | None = None
    ) -> None:
        self.value, self.phase, self.error = value, phase, error
        self.namespace = "synthetic"
        self.fetches: list[str] = []
        self.writes: list[tuple[Any, Any]] = []
        self.pulses = 0

    def fail(self, phase: str) -> None:
        if self.phase == phase:
            assert self.error is not None
            raise self.error

    def pulse(self, _: object) -> None:
        self.fail("heartbeat")
        self.pulses += 1

    def get_workflow_handle(self, identity: str, *, run_id: str) -> Any:
        assert identity == "synthetic-workflow"
        phase = "parent" if run_id == "synthetic-parent" else "current"

        async def fetch(**kwargs: Any) -> object:
            assert kwargs["rpc_timeout"] == timedelta(seconds=10)
            self.fetches.append(phase)
            self.fail(phase)
            return object()

        return SimpleNamespace(fetch_history=fetch)

    async def verify(self, *_: Any, **__: Any) -> Any:
        self.fail("verify")
        return SimpleNamespace(
            request=self.value,
            parent_closed_at=datetime(2026, 10, 23, tzinfo=UTC),
            parent_close_event_id=10,
            worker_build_id="synthetic-build",
            started_at=datetime(2026, 10, 23, tzinfo=UTC),
            run_generation=2,
            first_run_id="synthetic-parent",
        )

    async def record_continuation(self, execution: Any, receipt: Any, **kwargs: Any) -> None:
        self.fail("store")
        assert kwargs["request"] == self.value
        self.writes.append((execution, receipt))


def install(monkeypatch: pytest.MonkeyPatch, port: Port) -> TaskRunActivities:
    monkeypatch.setattr(
        "gridcrew_worker_tool.task_runs._execution_identity",
        lambda: ("synthetic", "synthetic-workflow", "synthetic-child"),
    )
    monkeypatch.setattr("gridcrew_worker_tool.task_runs.activity.heartbeat", port.pulse)
    monkeypatch.setattr("gridcrew_worker_tool.task_runs.verify_continuation_histories", port.verify)
    return TaskRunActivities(cast(SqlTemporalDispatchStore, port), cast(Client, port))


@pytest.mark.parametrize("phase", ["heartbeat", "parent", "current", "verify", "store"])
@pytest.mark.parametrize("kind", ["runtime", "value"])
async def test_all_host_errors_are_fixed_without_changing_fetch_vs_proof_retry_semantics(
    monkeypatch: pytest.MonkeyPatch, phase: str, kind: str
) -> None:
    error = RuntimeError(MARKER) if kind == "runtime" else ValueError(MARKER)
    p = Port(request(), phase, error)
    with pytest.raises(ApplicationError) as observed:
        await install(monkeypatch, p).register_continued_run(p.value)
    fixed = observed.value
    assert MARKER not in str(fixed) and fixed.__suppress_context__ and fixed.__cause__ is None
    permanent = kind == "value" and phase in {"verify", "store"}
    assert fixed.non_retryable is permanent
    assert fixed.type == (
        "GridCrewInvalidTaskFact" if permanent else "GridCrewTaskControlUnavailable"
    )
    assert not p.writes


@pytest.mark.parametrize("phase", ["heartbeat", "parent", "current", "verify", "store"])
@pytest.mark.parametrize("kind", ["async", "temporal"])
async def test_actual_cancellation_objects_remain_cancellation(
    monkeypatch: pytest.MonkeyPatch, phase: str, kind: str
) -> None:
    error = asyncio.CancelledError() if kind == "async" else CancelledError()
    p = Port(request(), phase, error)
    with pytest.raises(type(error)) as observed:
        await install(monkeypatch, p).register_continued_run(p.value)
    assert observed.value is error and not p.writes


@pytest.mark.parametrize("permanent", [False, True])
async def test_application_error_retry_flags_and_delay_survive_without_private_details(
    monkeypatch: pytest.MonkeyPatch, permanent: bool
) -> None:
    error = ApplicationError(
        MARKER,
        {"private": MARKER},
        type=MARKER,
        non_retryable=permanent,
        next_retry_delay=timedelta(seconds=3),
    )
    p = Port(request(), "parent", error)
    with pytest.raises(ApplicationError) as observed:
        await install(monkeypatch, p).register_continued_run(p.value)
    assert observed.value.non_retryable is permanent
    assert observed.value.next_retry_delay == error.next_retry_delay
    assert observed.value.category == error.category
    assert not observed.value.details and MARKER not in str(observed.value)


async def test_success_keeps_original_parent_child_and_exact_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = Port(request())
    await install(monkeypatch, p).register_continued_run(p.value)
    assert p.fetches == ["parent", "current"] and len(p.writes) == p.pulses == 1
    execution, receipt = p.writes[0]
    assert (
        execution.run_id == "synthetic-parent" and receipt.continued_run.run_id == "synthetic-child"
    )
