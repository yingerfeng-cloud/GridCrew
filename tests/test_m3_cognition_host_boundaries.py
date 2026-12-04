"""Actual cognition host/failure converter with explicit runtime and SDK-context ports.

These are offline host tests, not evidence of model calls, a native Worker, or SQL.
The pulse is synchronized through its real task; no arbitrary polling or timing sleeps.
"""

import asyncio
from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application import AuthorizationDenied
from gridcrew_application.cognitive_returns import CognitiveReturnJournal
from gridcrew_application.model_preparation import ModelCallPreparer
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_contracts.cognition import CognitiveStepResult, ModelInvocationReference
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
)
from gridcrew_worker_agent.cognition import CognitiveActivities
from temporalio import activity
from temporalio.api.failure.v1 import Failure
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError, ApplicationErrorCategory, CancelledError

from tests.fixtures.m3_agent_decisions import DecisionFixture

PRIVATE_MAIN = "synthetic-private-cognition-main-error"
PRIVATE_PULSE = "synthetic-private-cognition-pulse-error"
ERRORS: tuple[tuple[Callable[[str], Exception], str, bool], ...] = (
    (ValueError, "GridCrewCognitiveRejected", True),
    (TimeoutError, "GridCrewCognitiveRejected", True),
    (AuthorizationDenied, "GridCrewCognitiveDependency", True),
    (PlatformApplicationError, "GridCrewCognitiveDependency", False),
    (RuntimeError, "GridCrewCognitiveDependency", False),
)


def host(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[CognitiveActivities, AsyncMock, ModelCallRequest, Mock]:
    info = SimpleNamespace(
        is_local=False,
        attempt=1,
        activity_id="synthetic-cognition-host-id",
        activity_type=COGNITIVE_ACTIVITY_NAME,
        task_queue=COGNITIVE_TASK_QUEUE,
        retry_policy=RetryPolicy(maximum_attempts=2),
        heartbeat_timeout=timedelta(seconds=10),
        start_to_close_timeout=timedelta(seconds=90),
        schedule_to_close_timeout=timedelta(seconds=180),
    )
    heartbeat = Mock()
    monkeypatch.setattr(activity, "in_activity", lambda: True)
    monkeypatch.setattr(activity, "info", lambda: info)
    monkeypatch.setattr(activity, "heartbeat", heartbeat)
    request = DecisionFixture().m.request
    run = AsyncMock(
        return_value=CognitiveStepResult(
            invocation=ModelInvocationReference(
                call_id=uuid4(),
                request_hash=request.request_hash,
                state="unknown",
                reason_code="model.reconciliation_required",
            )
        )
    )
    return (
        CognitiveActivities(
            cast(BoundedCognitiveRuntime, SimpleNamespace(run=run)),
            journal=cast(CognitiveReturnJournal, Mock(record=AsyncMock())),
        ),
        run,
        request,
        heartbeat,
    )


async def encoded_failure(error: ApplicationError) -> Failure:
    """Use the actual client/Worker converter; checking str(error) is insufficient."""
    failure = Failure()
    await DATA_CONVERTER.encode_failure(error, failure)
    wire = failure.SerializeToString(deterministic=True)
    assert not failure.HasField("cause")
    assert PRIVATE_MAIN.encode() not in wire and PRIVATE_PULSE.encode() not in wire
    return failure


def fail_owned_pulse(heartbeat: Mock) -> tuple[asyncio.Event, list[asyncio.Task[object]]]:
    ready = asyncio.Event()
    tasks: list[asyncio.Task[object]] = []

    def fail(*_args: object) -> None:
        # The synchronous first beat must pass so this tests cleanup of a
        # genuinely failed owned task, rather than the first-beat boundary.
        if heartbeat.call_count == 1:
            return
        current = asyncio.current_task()
        assert current is not None
        tasks.append(current)
        ready.set()
        raise RuntimeError(PRIVATE_PULSE)

    heartbeat.side_effect = fail
    return ready, tasks


async def await_pulse(ready: asyncio.Event) -> None:
    # A failing host should fail the assertion instead of hanging the test run.
    async with asyncio.timeout(2):
        await ready.wait()


@pytest.mark.parametrize("factory,kind,permanent", ERRORS)
async def test_main_error_classification_and_real_failure_encoding_are_bounded(
    monkeypatch: pytest.MonkeyPatch,
    factory: Callable[[str], Exception],
    kind: str,
    permanent: bool,
) -> None:
    handler, run, request, _heartbeat = host(monkeypatch)
    run.side_effect = factory(PRIVATE_MAIN)
    with pytest.raises(ApplicationError) as observed:
        await handler.step(request)
    assert observed.value.type == kind and observed.value.non_retryable is permanent
    await encoded_failure(observed.value)
    run.assert_awaited_once_with(request)


@pytest.mark.parametrize("phase", ["heartbeat", "prepare", "runtime", "journal"])
@pytest.mark.parametrize("cancellation_type", [asyncio.CancelledError, CancelledError])
async def test_both_cancellation_objects_preserve_identity_before_and_after_preparation(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
    cancellation_type: type[BaseException],
) -> None:
    handler, run, request, heartbeat = host(monkeypatch)
    cancellation = cancellation_type()
    submitted: ModelCallRequest | ModelCallInputs = request
    prepare = AsyncMock(side_effect=cancellation)
    if phase == "heartbeat":
        heartbeat.side_effect = cancellation
    elif phase == "prepare":
        handler._preparer = cast(ModelCallPreparer, SimpleNamespace(prepare=prepare))
        submitted = ModelCallInputs.model_validate(
            request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
        )
    elif phase == "runtime":
        run.side_effect = cancellation
    else:
        cast(Mock, handler._journal).record.side_effect = cancellation
    with pytest.raises(cancellation_type) as observed:
        await handler.step(submitted)
    assert observed.value is cancellation
    if phase == "heartbeat":
        run.assert_not_awaited()
    elif phase == "prepare":
        prepare.assert_awaited_once_with(submitted)
        run.assert_not_awaited()
    else:
        run.assert_awaited_once_with(request)


@pytest.mark.parametrize("factory,kind,permanent", ERRORS)
async def test_failed_owned_pulse_does_not_replace_main_rejection_or_retry_classification(
    monkeypatch: pytest.MonkeyPatch,
    factory: Callable[[str], Exception],
    kind: str,
    permanent: bool,
) -> None:
    handler, run, request, heartbeat = host(monkeypatch)
    ready, pulses = fail_owned_pulse(heartbeat)

    async def fail_main(_request: ModelCallRequest) -> CognitiveStepResult:
        await await_pulse(ready)
        raise factory(PRIVATE_MAIN)

    run.side_effect = fail_main
    with pytest.raises(ApplicationError) as observed:
        await handler.step(request)
    assert observed.value.type == kind and observed.value.non_retryable is permanent
    await encoded_failure(observed.value)
    run.assert_awaited_once_with(request)
    assert len(pulses) == 1 and pulses[0].done()


@pytest.mark.parametrize("cancellation_type", [asyncio.CancelledError, CancelledError])
async def test_failed_owned_pulse_does_not_overwrite_main_cancellation(
    monkeypatch: pytest.MonkeyPatch,
    cancellation_type: type[BaseException],
) -> None:
    handler, run, request, heartbeat = host(monkeypatch)
    ready, pulses = fail_owned_pulse(heartbeat)
    cancellation = cancellation_type()

    async def cancel_main(_request: ModelCallRequest) -> CognitiveStepResult:
        await await_pulse(ready)
        raise cancellation

    run.side_effect = cancel_main
    with pytest.raises(cancellation_type) as observed:
        await handler.step(request)
    assert observed.value is cancellation
    run.assert_awaited_once_with(request)
    assert len(pulses) == 1 and pulses[0].done()


async def test_pulse_failure_after_success_is_sanitized_without_in_process_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, run, request, heartbeat = host(monkeypatch)
    ready, pulses = fail_owned_pulse(heartbeat)

    async def succeed_main(_request: ModelCallRequest) -> CognitiveStepResult:
        await await_pulse(ready)
        return cast(CognitiveStepResult, run.return_value)

    run.side_effect = succeed_main
    with pytest.raises(ApplicationError) as observed:
        await handler.step(request)
    assert observed.value.type == "GridCrewCognitiveDependency"
    assert observed.value.non_retryable is False
    await encoded_failure(observed.value)
    run.assert_awaited_once_with(request)
    assert len(pulses) == 1 and pulses[0].done()


async def test_success_returns_exact_reference_and_finishes_owned_pulse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, run, request, heartbeat = host(monkeypatch)
    ready = asyncio.Event()
    pulses: list[asyncio.Task[object]] = []

    def beat(*_args: object) -> None:
        if heartbeat.call_count == 1:
            return
        current = asyncio.current_task()
        assert current is not None
        pulses.append(current)
        ready.set()

    async def succeed_main(_request: ModelCallRequest) -> CognitiveStepResult:
        await await_pulse(ready)
        return cast(CognitiveStepResult, run.return_value)

    heartbeat.side_effect = beat
    run.side_effect = succeed_main
    returned = await handler.step(request)
    assert returned is run.return_value
    run.assert_awaited_once_with(request)
    assert heartbeat.call_count == 2
    for call in heartbeat.call_args_list:
        assert call.args == ({"phase": "bounded_cognition", "attempt": 1},)
        assert call.kwargs == {}
    assert len(pulses) == 1 and pulses[0].done()


async def test_first_heartbeat_value_error_is_technical_retryable_failure_before_preparation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, run, request, heartbeat = host(monkeypatch)
    heartbeat.side_effect = ValueError(PRIVATE_PULSE)
    prepare = AsyncMock()
    handler._preparer = cast(ModelCallPreparer, SimpleNamespace(prepare=prepare))
    inputs = ModelCallInputs.model_validate(
        request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
    )
    with pytest.raises(ApplicationError) as observed:
        await handler.step(inputs)
    assert observed.value.type == "GridCrewCognitiveDependency"
    assert observed.value.non_retryable is False
    await encoded_failure(observed.value)
    prepare.assert_not_awaited()
    run.assert_not_awaited()
    heartbeat.assert_called_once_with({"phase": "bounded_cognition", "attempt": 1})


@pytest.mark.parametrize("phase", ["heartbeat", "runtime", "journal"])
@pytest.mark.parametrize("permanent", [False, True])
async def test_sdk_retry_metadata_survives_without_private_message_details_or_cause(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
    permanent: bool,
) -> None:
    handler, run, request, heartbeat = host(monkeypatch)
    original = ApplicationError(
        PRIVATE_MAIN,
        {"synthetic_private_field": PRIVATE_PULSE},
        type=PRIVATE_MAIN,
        non_retryable=permanent,
        next_retry_delay=timedelta(seconds=3),
        category=ApplicationErrorCategory.BENIGN,
    )
    original.__cause__ = RuntimeError(PRIVATE_PULSE)
    if phase == "heartbeat":
        heartbeat.side_effect = original
    elif phase == "runtime":
        run.side_effect = original
    else:
        cast(Mock, handler._journal).record.side_effect = original
    with pytest.raises(ApplicationError) as observed:
        await handler.step(request)
    error = observed.value
    assert error.type == "GridCrewCognitiveDependency"
    assert error.non_retryable is permanent
    assert error.next_retry_delay == timedelta(seconds=3)
    assert error.category is ApplicationErrorCategory.BENIGN
    assert error.details == ()
    failure = await encoded_failure(error)
    assert failure.application_failure_info.non_retryable is permanent
    assert failure.application_failure_info.next_retry_delay.ToTimedelta() == timedelta(seconds=3)
    if phase == "heartbeat":
        run.assert_not_awaited()
    else:
        run.assert_awaited_once_with(request)


@pytest.mark.parametrize("factory,kind,permanent", ERRORS)
async def test_journal_rejection_never_reports_a_completed_host_return_or_loses_classification(
    monkeypatch: pytest.MonkeyPatch,
    factory: Callable[[str], Exception],
    kind: str,
    permanent: bool,
) -> None:
    handler, run, request, _heartbeat = host(monkeypatch)
    journal = cast(Mock, handler._journal)
    journal.record.side_effect = factory(PRIVATE_MAIN)
    with pytest.raises(ApplicationError) as observed:
        await handler.step(request)
    assert observed.value.type == kind and observed.value.non_retryable is permanent
    await encoded_failure(observed.value)
    run.assert_awaited_once_with(request)
    journal.record.assert_awaited_once_with(
        request,
        request,
        run.return_value,
        activity_id="synthetic-cognition-host-id",
        activity_attempt=1,
    )


@pytest.mark.parametrize("unfunded", [False, True])
async def test_success_journals_actual_original_funded_and_composite_return_objects(
    monkeypatch: pytest.MonkeyPatch,
    unfunded: bool,
) -> None:
    handler, run, request, _heartbeat = host(monkeypatch)
    submitted: ModelCallInputs | ModelCallRequest = request
    prepare = AsyncMock(return_value=request)
    if unfunded:
        submitted = ModelCallInputs.model_validate(
            request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
        )
        handler._preparer = cast(ModelCallPreparer, SimpleNamespace(prepare=prepare))
    journal = cast(Mock, handler._journal)
    returned = await handler.step(submitted)
    assert returned is run.return_value
    recorded = journal.record.call_args
    assert recorded.args[0] is submitted
    assert recorded.args[1] is run.call_args.args[0]
    assert recorded.args[2] is returned
    assert recorded.kwargs == {
        "activity_id": "synthetic-cognition-host-id",
        "activity_attempt": 1,
    }
    assert journal.record.await_count == 1 and run.await_count == 1
    if unfunded:
        prepare.assert_awaited_once_with(submitted)
        assert recorded.args[1] == request
    else:
        prepare.assert_not_awaited()
        assert recorded.args[1] is submitted
