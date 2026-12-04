"""Rebuild one Task plan from its exact persisted input/receipt/decision, with live proof.

No cached CheckedAgentDecision or model-provided count is an execution authority.
This reader does not schedule capabilities, change Task state, or create new Evidence.
"""

from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_application.agent_decisions import CheckedAgentDecision
from gridcrew_application.model_execution import NativeTaskAgentPlanVerifier
from gridcrew_application.task_agent_plans import task_agent_plan
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import (
    TaskAgentDecisionRequest,
    TaskAgentPlan,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.agent_decision_evidence import (
    RecordedAgentDecision,
    SqlAgentDecisionEvidence,
)
from gridcrew_persistence.model_call_models import ModelCall
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import ActivityOperation, Task
from gridcrew_persistence.task_agent_plan_reads import capture_plan_read
from gridcrew_persistence.task_agent_revision_sources import verify_current_revision_sources


def _inputs(request: ModelCallRequest) -> ModelCallInputs:
    return ModelCallInputs.model_validate(
        request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
    )


class _BoundPlanProof:
    """Read-only model revalidation is bound to the original Task plan Activity."""

    def __init__(
        self, native: NativeTaskAgentPlanVerifier, expected: TaskAgentDecisionRequest
    ) -> None:
        self._native, self._expected = native, expected

    async def verify(self, binding: ModelExecutionBinding, request: ModelCallRequest) -> None:
        if _inputs(request) != self._expected.inputs:
            raise InvalidMutation("Plan validation differs from the original model inputs")
        await self._native.verify(binding, self._expected)


class SqlTaskAgentPlanReader:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        decisions: SqlAgentDecisionEvidence,
        native: NativeTaskAgentPlanVerifier,
    ) -> None:
        self._sessions, self._decisions, self._native = sessions, decisions, native

    def with_native(self, native: NativeTaskAgentPlanVerifier) -> "SqlTaskAgentPlanReader":
        """Isolated rechecking for another exact Task control Activity."""
        return SqlTaskAgentPlanReader(self._sessions, self._decisions, native)

    async def read(
        self, request: TaskAgentDecisionRequest, *, native_activity_id: str | None = None
    ) -> TaskAgentPlan:
        plan, _checked = await self.read_checked(request, native_activity_id=native_activity_id)
        return plan

    async def read_checked(
        self, request: TaskAgentDecisionRequest, *, native_activity_id: str | None = None
    ) -> tuple[TaskAgentPlan, CheckedAgentDecision]:
        request = TaskAgentDecisionRequest.model_validate(request.model_dump())
        candidate, invocation = request.cognition.decision, request.cognition.invocation
        if (
            candidate is None
            or invocation.state != "candidate"
            or (
                candidate.call_id,
                candidate.receipt_id,
            )
            != (invocation.call_id, invocation.receipt_id)
        ):
            raise InvalidMutation("Task plan requires its exact persisted candidate invocation")
        async with self._sessions() as session, session.begin():
            call = await session.scalar(
                select(ModelCall).where(
                    ModelCall.tenant_id == request.tenant_id,
                    ModelCall.id == candidate.call_id,
                )
            )
            if call is None:
                raise ResourceNotFound("Task model call is unavailable")
            funded = _request(call)
            if (
                (call.tenant_id, call.id, call.state, call.request_hash)
                != (request.tenant_id, candidate.call_id, "received", invocation.request_hash)
                or funded.request_hash != invocation.request_hash
                or _inputs(funded) != request.inputs
            ):
                raise InvalidMutation("Task plan differs from its stored model request")
            await self._verify(session, request, funded)
        # Rebuild from stored source/transport bytes and current Registry/policies. The
        # expected reference forces read-only reuse; code/catalog drift cannot mint a
        # replacement decision or silently change an already scheduled Task plan.
        checked: RecordedAgentDecision = await self._decisions.with_native(
            _BoundPlanProof(self._native, request)
        ).record(funded, candidate.call_id, candidate.receipt_id, expected=candidate)
        if checked.evidence != candidate or checked.checked is None:
            raise InvalidMutation("Task decision is no longer a checked candidate")
        plan = task_agent_plan(
            candidate, checked.checked, read_execution_profile=request.read_execution_profile
        )
        async with self._sessions() as session, session.begin():
            task = None
            if native_activity_id is not None:
                task = await session.scalar(
                    select(Task)
                    .where(Task.tenant_id == request.tenant_id, Task.id == request.task_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if task is None:
                    raise ResourceNotFound("Task is unavailable")
            binding = await self._verify(session, request, funded)
            if native_activity_id is not None:
                assert task is not None
                await capture_plan_read(session, task, request, plan, binding, native_activity_id)
        return plan, checked.checked

    async def _verify(
        self,
        session: AsyncSession,
        request: TaskAgentDecisionRequest,
        funded: ModelCallRequest,
    ) -> ModelExecutionBinding:
        task = await session.scalar(
            select(Task).where(Task.tenant_id == request.tenant_id, Task.id == request.task_id)
        )
        if task is None:
            raise ResourceNotFound("Task is unavailable")
        binding = await _binding(session, task, funded, "reuse")
        await self._native.verify(binding, request)
        if request.inputs.context.input_revision > 1:
            candidate = request.cognition.decision
            assert candidate is not None
            call = await session.scalar(
                select(ModelCall).where(
                    ModelCall.tenant_id == task.tenant_id, ModelCall.id == candidate.call_id
                )
            )
            operation = (
                await session.get(ActivityOperation, (task.tenant_id, call.operation_id))
                if call is not None
                else None
            )
            if operation is None or operation.request_hash != funded.request_hash:
                raise InvalidMutation("Revised plan has no original funded operation")
            _, subject = await self._decisions._original_actor(
                session, funded, operation, candidate.evidence_id
            )
            await verify_current_revision_sources(
                session, self._decisions, self._decisions._authorization, subject, request.inputs
            )
            await self._native.verify(binding, request)
        return binding
