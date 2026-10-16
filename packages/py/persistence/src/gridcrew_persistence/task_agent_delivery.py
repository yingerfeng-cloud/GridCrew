"""Revalidate a complete delivery under its own native Activity; never impersonate a step."""

from gridcrew_application import InvalidMutation
from gridcrew_application.agent_decisions import CheckedAgentDecision
from gridcrew_application.model_execution import NativeTaskAgentDeliveryVerifier
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import (
    TaskAgentDecisionRequest,
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentStepRequest,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader
from gridcrew_persistence.task_agent_steps import CheckedTaskAgentStep


class _DeliveryProof:
    def __init__(
        self, native: NativeTaskAgentDeliveryVerifier, expected: TaskAgentDeliveryRequest
    ) -> None:
        self.native, self.expected = native, expected

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDecisionRequest
    ) -> None:
        if request != self.expected.decision:
            raise InvalidMutation("Delivery source differs from its exact original decision")
        await self.native.verify(binding, self.expected)


class SqlTaskAgentDeliveryReader:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        decisions: SqlAgentDecisionEvidence,
        native: NativeTaskAgentDeliveryVerifier,
    ) -> None:
        self._sessions, self._decisions, self._native = sessions, decisions, native

    async def read_checked(
        self, request: TaskAgentDeliveryRequest
    ) -> tuple[TaskAgentPlan, CheckedAgentDecision]:
        request = TaskAgentDeliveryRequest.model_validate(request.model_dump())
        plan, checked = await SqlTaskAgentPlanReader(
            self._sessions, self._decisions, _DeliveryProof(self._native, request)
        ).read_checked(request.decision)
        if plan != request.plan or plan.disposition != "execute" or plan.requires_approval:
            raise InvalidMutation("Delivery differs from its entire actual executable plan")
        return plan, checked

    async def step(
        self, request: TaskAgentDeliveryRequest, step: TaskAgentStepRequest
    ) -> CheckedTaskAgentStep:
        plan, checked = await self.read_checked(request)
        step = TaskAgentStepRequest.model_validate(step.model_dump())
        planned = next((s for s in plan.steps if s.step_key == step.step.step_key), None)
        receipts = {r.step_key: r for r in request.receipts}
        if (
            planned is None
            or step.decision != request.decision
            or step.step != planned
            or step.dependencies != tuple(receipts[k] for k in sorted(planned.depends_on))
        ):
            raise InvalidMutation("Delivery result does not belong to its exact complete plan")
        original = next(s for s in checked.steps if s.proposal.step_key == planned.step_key)
        if original.contract.effect != "read" or original.missing_parameters:
            raise InvalidMutation("Delivery contains an incomplete or unsupported capability")
        return CheckedTaskAgentStep(step, checked, original)
