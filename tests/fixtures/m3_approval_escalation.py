"""Real escalation/source stores with explicit SQL/IAM/blob/native and wall-clock boundaries."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast

import pytest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent_approval import Risk
from gridcrew_contracts.task_agent_approval_round import agent_approval_workflow_input
from gridcrew_contracts.task_agent_escalation import TaskAgentEscalationRequest
from gridcrew_persistence.task_agent_approval_documents import load_approval_document
from gridcrew_persistence.task_agent_approval_escalation import SqlTaskAgentApprovalEscalation
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_approval_replan import ReviewFixture


class EscalationNative:
    def __init__(self, f: "EscalationFixture") -> None:
        self.f = f
        self.calls = 0
        self.denied_at = 0

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentEscalationRequest
    ) -> None:
        self.calls += 1
        if (
            self.calls == self.denied_at
            or binding != self.f.escalation_request.source.parent
            or request != self.f.escalation_request
        ):
            raise ModelExecutionProofRejected("synthetic.escalation.not_current")


class EscalationFixture(ReviewFixture):
    escalation_request: TaskAgentEscalationRequest
    escalation_native: EscalationNative
    escalations: SqlTaskAgentApprovalEscalation
    clock_time: datetime

    @classmethod
    async def create(
        cls,
        monkeypatch: pytest.MonkeyPatch,
        dependency_risk: Risk | None = None,
        *,
        prepare_subject: bool = True,
        automatic_seconds: int | None = None,
        with_escalation: bool = True,
    ) -> "EscalationFixture":
        return cast(
            EscalationFixture,
            await super().create(
                monkeypatch,
                dependency_risk,
                prepare_subject=prepare_subject,
                automatic_seconds=automatic_seconds,
                with_escalation=with_escalation,
            ),
        )

    async def timed_out(self, monkeypatch: pytest.MonkeyPatch) -> TaskAgentEscalationRequest:
        await self.open_round()
        original = self.frame
        self.clock_time = original.deadline_at + timedelta(milliseconds=10)
        clock = SimpleNamespace(
            now=lambda tz=None: self.clock_time if tz else self.clock_time.replace(tzinfo=None)
        )
        for module in (
            "approval_activities",
            "task_agent_approval_rounds",
            "task_agent_approval_escalation",
            "task_agent_approved_plans",
            "task_agent_review_inputs",
        ):
            monkeypatch.setattr(f"gridcrew_persistence.{module}.datetime", clock)
        outcome = await self.approval_store.timeout(
            original, workflow_id=original.child_workflow_id, run_id="synthetic-child-run"
        )
        selected = self.clock_time + timedelta(milliseconds=10)
        self.escalation_request = TaskAgentEscalationRequest(
            source=original,
            outcome=outcome,
            child_run_id="synthetic-child-run",
            original_deadline=self.bootstrap.inputs.deadline,
            paused_at=datetime.now(UTC),
            selected_at=selected,
            deadline_at=selected + timedelta(hours=23),
        )
        self.clock_time = selected + timedelta(milliseconds=10)
        self.escalation_native = EscalationNative(self)
        self.escalations = SqlTaskAgentApprovalEscalation(
            cast(async_sessionmaker[AsyncSession], self), self.round_reader, self.escalation_native
        )
        return self.escalation_request

    async def escalated(self, monkeypatch: pytest.MonkeyPatch) -> None:
        await self.timed_out(monkeypatch)
        ref = await self.escalations.prepare(self.escalation_request)
        document, actual = await load_approval_document(
            cast(AsyncSession, self), self.task, ref.operation_id
        )
        assert actual == ref
        self.frame = agent_approval_workflow_input(document, ref)
