"""Worker-side read recovery; original Workflow/authority checks remain the oracle."""

from datetime import timedelta
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from gridcrew_contracts.model_execution import ModelActivityAdmission, ModelExecutionProofRejected
from gridcrew_worker_agent.model_admission_recovery import (
    RestartTolerantModelExecutionVerifier,
    RestartTolerantRemainingModelExecutionVerifier,
)
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode

from tests.fixtures.m3_model_admission_sdk import ModelAdmissionFixture


def recovery_fixture(
    monkeypatch: pytest.MonkeyPatch, usage_based: bool = False
) -> ModelAdmissionFixture:
    value = ModelAdmissionFixture(monkeypatch)
    kind = (
        RestartTolerantRemainingModelExecutionVerifier
        if usage_based
        else RestartTolerantModelExecutionVerifier
    )
    value.proof = kind(cast(Client, value))
    return value


@pytest.mark.parametrize("usage_based", [False, True])
@pytest.mark.parametrize("stage", ["query", "describe"])
@pytest.mark.parametrize(
    "status",
    [
        None,
        RPCStatusCode.CANCELLED,
        RPCStatusCode.UNAVAILABLE,
        RPCStatusCode.DEADLINE_EXCEEDED,
        RPCStatusCode.RESOURCE_EXHAUSTED,
    ],
)
async def test_second_native_attempt_recovers_a_transient_read_without_another_activity(
    monkeypatch: pytest.MonkeyPatch, stage: str, status: RPCStatusCode | None, usage_based: bool
) -> None:
    f = recovery_fixture(monkeypatch, usage_based)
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
    f = recovery_fixture(monkeypatch)
    query = AsyncMock(side_effect=RPCError("private-read-error", RPCStatusCode.UNAVAILABLE, b""))
    monkeypatch.setattr(f, "query", query)
    with pytest.raises(ModelExecutionProofRejected, match="native_unavailable") as failure:
        await f.proof.verify(f.binding, f.request)
    assert query.await_count == 5 and f.events == []
    assert "private" not in str(failure.value)


@pytest.mark.parametrize(
    "status",
    [
        RPCStatusCode.NOT_FOUND,
        RPCStatusCode.PERMISSION_DENIED,
        RPCStatusCode.INVALID_ARGUMENT,
    ],
)
async def test_definitive_native_read_rejection_is_not_repeated(
    monkeypatch: pytest.MonkeyPatch, status: RPCStatusCode
) -> None:
    f = recovery_fixture(monkeypatch)
    query = AsyncMock(side_effect=RPCError("private", status, b""))
    monkeypatch.setattr(f, "query", query)
    with pytest.raises(ModelExecutionProofRejected, match="native_unavailable"):
        await f.proof.verify(f.binding, f.request)
    assert query.await_count == 1 and f.events == []


async def test_recovered_read_cannot_reuse_a_cancelled_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = recovery_fixture(monkeypatch)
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
    f = recovery_fixture(monkeypatch)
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
    import gridcrew_worker_agent.model_admission_recovery as module

    f = recovery_fixture(monkeypatch)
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

    import gridcrew_worker_agent.model_admission_recovery as module

    f = recovery_fixture(monkeypatch)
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


async def test_remote_read_cancel_does_not_repeat_after_actual_activity_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = recovery_fixture(monkeypatch)

    async def remote_cancel(*_args: Any, **_kwargs: Any) -> ModelActivityAdmission:
        f.cancelled = True
        raise RPCError("private", RPCStatusCode.CANCELLED, b"")

    query = AsyncMock(side_effect=remote_cancel)
    monkeypatch.setattr(f, "query", query)
    with pytest.raises(ModelExecutionProofRejected, match="native_context_mismatch"):
        await f.proof.verify(f.binding, f.request)
    assert query.await_count == 1 and f.events == []


async def test_actual_coroutine_cancellation_is_not_a_retryable_remote_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    f = recovery_fixture(monkeypatch)
    cancellation = asyncio.CancelledError("private")
    query = AsyncMock(side_effect=cancellation)
    monkeypatch.setattr(f, "query", query)
    with pytest.raises(asyncio.CancelledError) as caught:
        await f.proof.verify(f.binding, f.request)
    assert caught.value is cancellation
    assert query.await_count == 1 and f.events == []


async def test_old_sticky_route_can_clear_after_four_cancelled_read_rpcs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = recovery_fixture(monkeypatch, usage_based=True)
    f.info.attempt = f.pending.attempt = 2
    query = AsyncMock(
        side_effect=[
            *(RPCError("private", RPCStatusCode.CANCELLED, b"") for _ in range(4)),
            f.state,
        ]
    )
    monkeypatch.setattr(f, "query", query)
    await f.proof.verify(f.binding, f.request)
    assert query.await_count == 5
    assert f.events == ["describe"]
