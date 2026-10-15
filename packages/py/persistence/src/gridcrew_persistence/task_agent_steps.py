"""Read the immutable source for a pending read-only capability; no tool or journal writes.

The returned value is not an execution permit. Dependency receipts still require their
concrete SkillRun/ToolCall and Artifact/Evidence proof before parameter materialization.
"""

from dataclasses import dataclass, field

from gridcrew_application import InvalidMutation
from gridcrew_application.agent_decisions import CheckedAgentDecision, CheckedAgentStep
from gridcrew_application.model_execution import NativeTaskAgentStepVerifier
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest, TaskAgentStepRequest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader


class _BoundStepProof:
    def __init__(self, native: NativeTaskAgentStepVerifier, expected: TaskAgentStepRequest) -> None:
        self._native, self._expected = native, expected

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDecisionRequest
    ) -> None:
        if request != self._expected.decision:
            raise InvalidMutation("Capability source differs from its exact original decision")
        await self._native.verify(binding, self._expected)


@dataclass(frozen=True, slots=True)
class CheckedTaskAgentStep:
    request: TaskAgentStepRequest = field(repr=False)
    decision: CheckedAgentDecision = field(repr=False)
    step: CheckedAgentStep = field(repr=False)


class SqlTaskAgentStepReader:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        decisions: SqlAgentDecisionEvidence,
        native: NativeTaskAgentStepVerifier,
    ) -> None:
        self._sessions, self._decisions, self._native = sessions, decisions, native

    async def read(self, request: TaskAgentStepRequest) -> CheckedTaskAgentStep:
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        reader = SqlTaskAgentPlanReader(
            self._sessions, self._decisions, _BoundStepProof(self._native, request)
        )
        plan, checked = await reader.read_checked(request.decision)
        if plan.disposition != "execute" or plan.requires_approval:
            raise InvalidMutation("Capability source requires controlled intervention")
        planned = [s for s in plan.steps if s.step_key == request.step.step_key]
        if len(planned) != 1 or planned[0] != request.step:
            raise InvalidMutation("Capability differs from its exact persisted planned step")
        source = next(s for s in checked.steps if s.proposal.step_key == request.step.step_key)
        if source.contract.effect != "read" or source.missing_parameters:
            raise InvalidMutation("Capability source is not a complete read-only proposal")
        return CheckedTaskAgentStep(request, checked, source)
