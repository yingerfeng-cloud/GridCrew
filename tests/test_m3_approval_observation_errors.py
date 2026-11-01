"""Actual approval error normalization; no native/SQL/model operations."""

from unittest.mock import AsyncMock

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts import ApprovalCommandMessage
from gridcrew_contracts.model_execution import (
    ModelExecutionProofRejected,
    NativeObservationUnavailable,
)
from gridcrew_worker_tool.approval_activities import _activity_error

from tests.fixtures.m3_approval_round import ApprovalRoundFixture


@pytest.mark.parametrize(
    "error,retryable",
    [
        (NativeObservationUnavailable("approval.round.native_unavailable"), True),
        (ModelExecutionProofRejected("approval.round.native_unavailable"), False),
        (ModelExecutionProofRejected("approval.round.deadline"), False),
        (AuthorizationDenied("synthetic private payload"), False),
        (InvalidMutation("synthetic private payload"), False),
        (ValueError("synthetic private payload"), False),
        (RuntimeError("synthetic private dependency detail"), True),
    ],
)
def test_only_typed_observation_unavailability_uses_existing_bounded_retry_class(
    error: Exception,
    retryable: bool,
) -> None:
    failure = _activity_error(error)
    assert failure.non_retryable is not retryable
    assert failure.type == (
        "GridCrewApprovalStoreUnavailable" if retryable else "GridCrewInvalidTaskFact"
    )
    assert failure.message == "Approval Activity failed"
    assert len(failure.details) == 1
    detail = failure.details[0]
    assert detail["profile"] == "gridcrew.approval.failure.v1"
    assert detail["phase"] == "unknown" and detail["stage"] == "approval.unknown"
    assert set(detail) == {"profile", "phase", "stage", "reason_code"}
    assert str(error) not in str(failure)


@pytest.mark.parametrize(
    "kind", [ValueError, RuntimeError, InvalidMutation, ModelExecutionProofRejected]
)
def test_failure_details_never_expose_untrusted_error_values(kind: type[Exception]) -> None:
    private = "synthetic-private-value-with-body-SQL-and-key"
    failure = _activity_error(kind(private), phase="begin")
    assert failure.details == (
        {
            "profile": "gridcrew.approval.failure.v1",
            "phase": "begin",
            "stage": "approval.begin",
            "reason_code": "approval.failure_unknown",
        },
    )
    assert private not in repr(failure.details)


def test_failure_details_do_not_evaluate_exception_text() -> None:
    class Private(ValueError):
        def __str__(self) -> str:
            raise AssertionError("private exception text must not be inspected")

    failure = _activity_error(Private("private"), phase="begin")
    assert failure.details[0]["reason_code"] == "approval.failure_unknown"


@pytest.mark.parametrize(
    "error,retryable",
    [
        (NativeObservationUnavailable("approval.round.native_unavailable"), True),
        (ModelExecutionProofRejected("approval.round.native_unavailable"), False),
        (AuthorizationDenied("synthetic private payload"), False),
        (ValueError("synthetic invalid native response"), False),
    ],
)
async def test_unavailable_read_does_not_persist_a_permanent_human_command_rejection(
    monkeypatch: pytest.MonkeyPatch, error: Exception, retryable: bool
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    await f.open_round()
    command = f.command()
    message = ApprovalCommandMessage(
        tenant_id=f.task.tenant_id,
        task_id=f.task.id,
        approval_id=f.frame.approval_id,
        command_id=command.command_id,
        round=1,
    )
    assert f.round_reader.native is not None
    native = f.round_reader.native.verify
    fault = AsyncMock(side_effect=error)
    monkeypatch.setattr(f.round_reader.native, "verify", fault)

    if retryable:
        with pytest.raises(NativeObservationUnavailable):
            await f.approval_store.decide(
                message, workflow_id=f.frame.child_workflow_id, run_id="synthetic-child-run"
            )
        assert not f.decisions and not f.command_receipts
    else:
        rejected = await f.approval_store.decide(
            message, workflow_id=f.frame.child_workflow_id, run_id="synthetic-child-run"
        )
        assert rejected.phase == "rejected"
        assert rejected.result_code == "approval_subject_changed"
        assert not f.decisions
        assert len(f.command_receipts) == 1
    assert f.rounds[f.frame.approval_id, 1].status_view == "pending"
    assert fault.await_count == 1

    monkeypatch.setattr(f.round_reader.native, "verify", native)
    recovered = await f.approval_store.decide(
        message, workflow_id=f.frame.child_workflow_id, run_id="synthetic-child-run"
    )
    assert recovered.phase == ("completed" if retryable else "rejected")
    assert len(f.decisions) == (1 if retryable else 0)
    assert len(f.command_receipts) == (2 if retryable else 1)
    assert (
        await f.approval_store.decide(
            message, workflow_id=f.frame.child_workflow_id, run_id="synthetic-child-run"
        )
        == recovered
    )
