"""Actual revision preparation, controlled facts and time credit; infrastructure is doubled."""

from copy import deepcopy
from datetime import timedelta

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent_resume import TaskAgentResumeDocument, TaskAgentResumeRequest

from tests.fixtures.m3_task_resume import ResumePreparationFixture


async def test_preparation_uses_new_values_digest_with_remaining_time_after_long_human_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ResumePreparationFixture.create(monkeypatch)
    old = f.task.input_digest, deepcopy(f.task.input_manifest)
    result = await f.prepare_resume()
    assert result.inputs.context.input_revision == 2
    assert f.revision is not None
    assert result.inputs.context.input_digest == f.revision.input_digest
    assert result.inputs.context.logical_step == "input-plan-2"
    assert result.inputs.deadline == f.resume.deadline and result.max_automatic_seconds == 280
    assert result.capabilities == f.bootstrap.capabilities
    assert len(f.operations) == 2 and f.native_calls == 2
    assert old == (f.task.input_digest, f.task.input_manifest)
    doc = TaskAgentResumeDocument.model_validate(
        next(
            op.external_receipt
            for op in f.operations.values()
            if op.operation_type == "task_agent_resume"
        )
    )
    assert doc.bootstrap == result and doc.request == f.resume
    assert f.round.held_amount == 0 and f.round.settled_amount == 0
    f.now += timedelta(seconds=10)
    assert await f.prepare_resume() == result and len(f.operations) == 2


@pytest.mark.parametrize(
    "change",
    [
        "native",
        "late_native",
        "revision",
        "digest",
        "source",
        "requester",
        "actor",
        "original",
        "budget",
        "disabled",
        "time",
        "reader",
    ],
)
async def test_invalid_current_resume_creates_no_preparation_or_funding(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await ResumePreparationFixture.create(monkeypatch)
    assert f.revision is not None
    if change == "native":
        f.deny_native_at = 1
    elif change == "late_native":
        f.deny_native_at = 2
    elif change == "revision":
        f.revision.revision = 2
    elif change == "digest":
        f.revision.input_digest = "a" * 64
    elif change == "source":
        f.opening.schema = {**f.opening.schema, "input_revision": 2}
    elif change == "requester":
        f.requester.status = "disabled"
    elif change == "actor":
        f.actor.status = "disabled"
    elif change == "original":
        next(iter(f.operations.values())).result_digest = "e" * 64
    elif change == "budget":
        f.funding = None  # type: ignore[assignment]
    elif change == "disabled":
        f.employee.status = "disabled"
    elif change == "time":
        f.now = f.resume.deadline + timedelta(seconds=1)
    else:
        f.preparer._revisions = None
    with pytest.raises(
        (InvalidMutation, AuthorizationDenied, IdempotencyConflict, ModelExecutionProofRejected)
    ):
        await f.prepare_resume()
    assert len(f.operations) == 1
    assert f.round.held_amount == 0 and f.round.settled_amount == 0


async def test_retry_cannot_replace_its_original_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    f = await ResumePreparationFixture.create(monkeypatch)
    await f.prepare_resume()
    f.resume = TaskAgentResumeRequest.model_validate(
        {
            **f.resume.model_dump(),
            "resumed_at": f.resume.resumed_at + timedelta(seconds=1),
            "deadline": f.resume.deadline + timedelta(seconds=1),
        }
    )
    with pytest.raises(IdempotencyConflict):
        await f.prepare_resume()
    assert len(f.operations) == 2
