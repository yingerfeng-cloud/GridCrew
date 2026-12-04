"""Read immutable pending capability sources, including a protected approved publication.

The returned value is not an execution permit. Dependency receipts still require their
concrete SkillRun/ToolCall and Artifact/Evidence proof before parameter materialization.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from gridcrew_application import InvalidMutation
from gridcrew_application.agent_decisions import CheckedAgentDecision, CheckedAgentStep
from gridcrew_application.model_execution import NativeTaskAgentStepVerifier
from gridcrew_application.task_agent_approvals import TaskAgentApprovalPreviewReader
from gridcrew_contracts.document_publications import (
    PUBLICATION_TOOL_BINDING,
    DocumentPublicationInput,
)
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest, TaskAgentStepRequest
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.model_call_models import ModelCall
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.task_agent_approved_plans import SqlTaskAgentApprovedPlans
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader, _inputs


class _BoundStepProof:
    def __init__(self, native: NativeTaskAgentStepVerifier, expected: TaskAgentStepRequest) -> None:
        self._native, self._expected = native, expected
        self.binding: ModelExecutionBinding | None = None

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDecisionRequest
    ) -> None:
        if request != self._expected.decision:
            raise InvalidMutation("Capability source differs from its exact original decision")
        await self._native.verify(binding, self._expected)
        if self.binding is not None and self.binding != binding:
            raise InvalidMutation("Capability native source changed during verification")
        self.binding = binding


@dataclass(frozen=True, slots=True)
class CheckedTaskAgentStep:
    request: TaskAgentStepRequest = field(repr=False)
    decision: CheckedAgentDecision = field(repr=False)
    step: CheckedAgentStep = field(repr=False)


TaskAgentStepSourceRead = Callable[[TaskAgentStepRequest], Awaitable[CheckedTaskAgentStep]]


class _BracketedStepRead:
    """Semantic projection inside one read-only operation; never an execution permission."""

    def __init__(
        self,
        reader: "SqlTaskAgentStepReader",
        execution: tuple[CheckedTaskAgentStep, ModelExecutionBinding],
        authorize: Callable[[TaskAgentStepRequest], Awaitable[None]],
    ) -> None:
        self._reader, self._execution, self._authorize = reader, execution, authorize
        self._active, self.finished = True, False

    def _require_active(self) -> None:
        if not self._active or self.finished:
            raise InvalidMutation("Capability source projection is outside its read boundary")

    async def read(self, request: TaskAgentStepRequest) -> CheckedTaskAgentStep:
        self._require_active()
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        if request != self._execution[0].request:
            raise InvalidMutation("Capability projection differs from its exact parent request")
        await self._authorize(request)
        result = await self._reader.current_step(request, self._execution)
        self._require_active()
        await self._authorize(request)
        self._require_active()
        return result

    async def finish(self, refresh: Callable[[], Awaitable[None]] | None = None) -> None:
        self._require_active()
        request = self._execution[0].request
        await self._authorize(request)
        current = await self._reader.read_execution(request)
        self._require_active()
        if current != self._execution:
            raise InvalidMutation("Complete capability source changed during its read")
        if refresh is not None:
            await refresh()
            self._require_active()
        self.finished = True


class SqlTaskAgentStepReader:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        decisions: SqlAgentDecisionEvidence,
        native: NativeTaskAgentStepVerifier,
        previews: TaskAgentApprovalPreviewReader | None = None,
    ) -> None:
        self._sessions, self._decisions, self._native = sessions, decisions, native
        self._previews = previews

    async def read(self, request: TaskAgentStepRequest) -> CheckedTaskAgentStep:
        return (await self.read_execution(request))[0]

    async def read_execution(
        self, request: TaskAgentStepRequest
    ) -> tuple[CheckedTaskAgentStep, ModelExecutionBinding]:
        self._decisions.require_active_session()
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        proof = _BoundStepProof(self._native, request)
        reader = SqlTaskAgentPlanReader(self._sessions, self._decisions, proof)
        if request.approval is not None:

            async def verify(binding: ModelExecutionBinding) -> None:
                await proof.verify(binding, request.decision)

            plan, checked, _ = await SqlTaskAgentApprovedPlans(
                self._sessions, self._decisions, self._previews
            ).read(request, verify)
        else:
            plan, checked = await reader.read_checked(request.decision)
        if request.approval is None and (plan.disposition != "execute" or plan.requires_approval):
            raise InvalidMutation("Capability source requires controlled intervention")
        planned = [s for s in plan.steps if s.step_key == request.step.step_key]
        if len(planned) != 1 or planned[0] != request.step:
            raise InvalidMutation("Capability differs from its exact persisted planned step")
        if request.approval is not None and request.approval.plan_checksum != payload_checksum(
            plan.model_dump(mode="json")
        ):
            raise InvalidMutation("Approved capability plan changed")
        source = next(s for s in checked.steps if s.proposal.step_key == request.step.step_key)
        if source.missing_parameters or (
            source.contract.effect != "read"
            and not (
                source.contract.effect == "write"
                and request.approval is not None
                and self._previews is not None
                and source.contract.binding.binding_id == PUBLICATION_TOOL_BINDING
                and source.contract.input_type is DocumentPublicationInput
            )
        ):
            raise InvalidMutation("Capability source is not a supported complete approved proposal")
        if proof.binding is None:
            raise InvalidMutation("Capability requires its actual verified native source")
        self._decisions.require_active_session()
        return CheckedTaskAgentStep(request, checked, source), proof.binding

    async def current_step(
        self,
        request: TaskAgentStepRequest,
        execution: tuple[CheckedTaskAgentStep, ModelExecutionBinding],
    ) -> CheckedTaskAgentStep:
        """Refresh exact native/request/revision facts without rebuilding immutable semantics."""
        self._decisions.require_active_session()
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        original, binding = execution
        if request != original.request:
            raise InvalidMutation("Capability projection differs from its exact parent request")
        if request.approval is not None:
            raise InvalidMutation("Approved capability sources require their complete reader")
        candidate = request.decision.cognition.decision
        assert candidate is not None
        proof = _BoundStepProof(self._native, request)
        reader = SqlTaskAgentPlanReader(self._sessions, self._decisions, proof)
        async with self._sessions() as session, session.begin():
            call = await session.scalar(
                select(ModelCall).where(
                    ModelCall.tenant_id == request.decision.tenant_id,
                    ModelCall.id == candidate.call_id,
                )
            )
            if call is None:
                raise InvalidMutation("Capability projection lost its original model call")
            funded = _request(call)
            if (
                call.state != "received"
                or call.request_hash != request.decision.cognition.invocation.request_hash
                or funded.request_hash != call.request_hash
                or _inputs(funded) != request.decision.inputs
                or await reader._verify(session, request.decision, funded) != binding
            ):
                raise InvalidMutation("Capability projection lost its current native source")
        self._decisions.require_active_session()
        return original

    @asynccontextmanager
    async def bracketed_read(
        self,
        request: TaskAgentStepRequest,
        authorize: Callable[[TaskAgentStepRequest], Awaitable[None]],
    ) -> AsyncIterator[_BracketedStepRead]:
        """Require complete source equality before/after one explicitly finished read."""
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        if request.approval is not None:
            raise InvalidMutation("Approved capability sources cannot enter a projected read")
        await authorize(request)
        scope = _BracketedStepRead(self, await self.read_execution(request), authorize)
        try:
            yield scope
            if not scope.finished:
                raise InvalidMutation("Capability source read was not completely revalidated")
        finally:
            scope._active = False
