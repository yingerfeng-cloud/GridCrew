"""Actual subject/decision/receipt consumption; SQL/IAM/native/storage are explicit doubles."""

from datetime import timedelta
from typing import cast

import pytest
from gridcrew_application import AuthorizationService
from gridcrew_contracts import ApprovalCommandMessage
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalDocument
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_approval_round import ApprovalRoundFixture, RoundAuthorization


async def approved_step(monkeypatch: pytest.MonkeyPatch, *, limit: int | None = None):  # type: ignore[no-untyped-def]
    f = await ApprovalRoundFixture.create(monkeypatch)
    await f.open_round()
    command = f.command("conditionally_approved" if limit else "approved")
    if limit:
        command.payload = {
            **command.payload,
            "conditions": {
                "max_output_bytes": limit,
                "require_source_checksum": f.decision_request.inputs.input_references[0].checksum,
            },
        }
    result = await f.approval_store.decide(
        ApprovalCommandMessage(
            tenant_id=f.task.tenant_id,
            task_id=f.task.id,
            approval_id=f.frame.approval_id,
            command_id=command.command_id,
            round=1,
        ),
        workflow_id=f.frame.child_workflow_id,
        run_id="synthetic-child-run",
    )
    outcome = result.approval_outcome
    assert outcome is not None
    document = TaskAgentApprovalDocument.model_validate(
        f.subject_operations[f.frame.preparation.operation_id].external_receipt
    )
    paused, resumed = (
        document.prepared_at + timedelta(microseconds=1),
        outcome.decided_at + timedelta(microseconds=1),
    )
    credit = (f.decision_request.inputs.deadline - paused) // timedelta(microseconds=1)
    reference = TaskAgentApprovalExecution(
        approval_id=f.frame.approval_id,
        round=1,
        subject_digest=f.frame.subject_digest,
        preparation_operation_id=f.frame.preparation.operation_id,
        preparation_checksum=f.frame.preparation.document_checksum,
        plan_checksum=document.subject.plan_checksum,
        child_workflow_id=f.frame.child_workflow_id,
        child_run_id="synthetic-child-run",
        outcome_checksum=payload_checksum(outcome.model_dump(mode="json")),
        original_deadline=f.decision_request.inputs.deadline,
        approval_deadline=f.frame.deadline_at,
        paused_at=paused,
        resumed_at=resumed,
        remaining_microseconds=credit,
        deadline=min(resumed + timedelta(microseconds=credit), f.frame.deadline_at),
        max_output_bytes=outcome.conditions.max_output_bytes if outcome.conditions else None,
        require_source_checksum=outcome.conditions.require_source_checksum
        if outcome.conditions
        else None,
    )
    plan = await f.plan_reader.read(f.decision_request)
    request = TaskAgentStepRequest(
        decision=f.decision_request, step=plan.steps[0], approval=reference
    )
    f.producer._authorization = cast(AuthorizationService, RoundAuthorization(f))

    class Native:
        calls = 0
        denied = False

        async def verify(self, binding, actual):  # type: ignore[no-untyped-def]
            self.calls += 1
            assert binding == f.frame.parent and actual.decision == request.decision
            if self.denied:
                raise ValueError("Synthetic current approved Activity unavailable")

    native = Native()
    reader = SqlTaskAgentStepReader(cast(async_sessionmaker[AsyncSession], f), f.producer, native)
    return f, reader, request, native
