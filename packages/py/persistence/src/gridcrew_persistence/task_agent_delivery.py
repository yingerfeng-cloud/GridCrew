"""Revalidate a complete delivery under its own native Activity; never impersonate a step."""

from __future__ import annotations

from gridcrew_application import InvalidMutation
from gridcrew_application.agent_decisions import CheckedAgentDecision
from gridcrew_application.model_execution import NativeTaskAgentDeliveryVerifier
from gridcrew_application.task_agent_approvals import TaskAgentApprovalPreviewReader
from gridcrew_contracts.document_publications import (
    PUBLICATION_TOOL_BINDING,
    DocumentPublicationInput,
)
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import (
    TaskAgentDecisionRequest,
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentStepRequest,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.task_agent_approved_plans import SqlTaskAgentApprovedPlans
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader
from gridcrew_persistence.task_agent_steps import CheckedTaskAgentStep


class _DeliveryProof:
    def __init__(
        self, native: NativeTaskAgentDeliveryVerifier, expected: TaskAgentDeliveryRequest
    ) -> None:
        self.native, self.expected = native, expected
        self.binding: ModelExecutionBinding | None = None

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDecisionRequest
    ) -> None:
        if request != self.expected.decision:
            raise InvalidMutation("Delivery source differs from its exact original decision")
        await self.native.verify(binding, self.expected)
        if self.binding is not None and self.binding != binding:
            raise InvalidMutation("Delivery native source changed during verification")
        self.binding = binding


class SqlTaskAgentDeliveryReader:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        decisions: SqlAgentDecisionEvidence,
        native: NativeTaskAgentDeliveryVerifier,
        previews: TaskAgentApprovalPreviewReader | None = None,
    ) -> None:
        self._sessions, self._decisions, self._native = sessions, decisions, native
        self._previews = previews

    def with_session(self, session: AsyncSession) -> SqlTaskAgentDeliveryReader:
        """Keep decision/usage revalidation inside the caller's delivery transaction."""
        return SqlTaskAgentDeliveryReader(
            self._sessions, self._decisions.with_session(session), self._native, self._previews
        )

    async def read_checked(
        self, request: TaskAgentDeliveryRequest
    ) -> tuple[TaskAgentPlan, CheckedAgentDecision]:
        plan, checked, _ = await self.read_execution(request)
        return plan, checked

    async def read_execution(
        self, request: TaskAgentDeliveryRequest
    ) -> tuple[TaskAgentPlan, CheckedAgentDecision, ModelExecutionBinding]:
        self._decisions.require_active_session()
        request = TaskAgentDeliveryRequest.model_validate(request.model_dump())
        if request.approval is not None:

            async def verify(binding: ModelExecutionBinding) -> None:
                await self._native.verify(binding, request)

            plan, checked, binding = await SqlTaskAgentApprovedPlans(
                self._sessions, self._decisions, self._previews
            ).read(request, verify)
            if plan != request.plan:
                raise InvalidMutation("Approved delivery differs from its exact original plan")
            self._decisions.require_active_session()
            return plan, checked, binding
        proof = _DeliveryProof(self._native, request)
        plan, checked = await SqlTaskAgentPlanReader(
            self._sessions, self._decisions, proof
        ).read_checked(request.decision)
        if plan != request.plan or plan.disposition != "execute" or plan.requires_approval:
            raise InvalidMutation("Delivery differs from its entire actual executable plan")
        if proof.binding is None:
            raise InvalidMutation("Delivery requires an actual verified native source")
        self._decisions.require_active_session()
        return plan, checked, proof.binding

    async def step(
        self, request: TaskAgentDeliveryRequest, step: TaskAgentStepRequest
    ) -> CheckedTaskAgentStep:
        plan, checked = await self.read_checked(request)
        return self._project_step(request, step, plan, checked)

    async def current_step(
        self,
        request: TaskAgentDeliveryRequest,
        step: TaskAgentStepRequest,
        execution: tuple[TaskAgentPlan, CheckedAgentDecision, ModelExecutionBinding],
    ) -> CheckedTaskAgentStep:
        """Project one step inside a single independently fenced delivery read.

        The caller must re-read the complete execution after its output I/O. Each
        projection still checks the exact live native delivery; this tuple is not
        an execution permit or a cache shared with another read or Activity.
        """
        self._decisions.require_active_session()
        plan, checked, binding = execution
        projected = self._project_step(request, step, plan, checked)
        await self._native.verify(binding, request)
        self._decisions.require_active_session()
        return projected

    def _project_step(
        self,
        request: TaskAgentDeliveryRequest,
        step: TaskAgentStepRequest,
        plan: TaskAgentPlan,
        checked: CheckedAgentDecision,
    ) -> CheckedTaskAgentStep:
        step = TaskAgentStepRequest.model_validate(step.model_dump())
        planned = next((s for s in plan.steps if s.step_key == step.step.step_key), None)
        receipts = {r.step_key: r for r in request.receipts}
        if (
            plan != request.plan
            or planned is None
            or step.decision != request.decision
            or step.step != planned
            or step.dependencies != tuple(receipts[k] for k in sorted(planned.depends_on))
            or step.approval != request.approval
        ):
            raise InvalidMutation("Delivery result does not belong to its exact complete plan")
        original = next(s for s in checked.steps if s.proposal.step_key == planned.step_key)
        if original.missing_parameters or (
            original.contract.effect != "read"
            and not (
                original.contract.effect == "write"
                and request.approval is not None
                and self._previews is not None
                and original.contract.binding.binding_id == PUBLICATION_TOOL_BINDING
                and original.contract.input_type is DocumentPublicationInput
            )
        ):
            raise InvalidMutation("Delivery contains an incomplete or unsupported capability")
        return CheckedTaskAgentStep(step, checked, original)
