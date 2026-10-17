"""Actual handoff/input stores; SQL, IAM, stored original plan and export are doubles."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

from gridcrew_application import AuthorizationService, AuthorizationSubject
from gridcrew_application.agent_handoff_context import SYNTHETIC_HANDOFF_CONTEXT
from gridcrew_contracts import InputCommandMessage, InputRevisionOutcome, TaskWorkflowInput
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.task_agent_handoff import handoff_input_schema
from gridcrew_contracts.task_agent_handoff_values import TaskAgentHandoffInputSchema
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import (
    DigitalEmployee,
    EmployeeRelease,
    InputRevision,
    Principal,
    TenantMembership,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_agent_control_facts import TaskAgentControlContext
from gridcrew_persistence.task_agent_controls import SqlTaskAgentControlStore
from gridcrew_persistence.task_input_revisions import SqlTaskInputRevisionReader
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_task_input_opening import InputOpeningFixture
from tests.fixtures.m3_task_plan import plan_request


class HandoffFixture(InputOpeningFixture):
    handoff_schema: TaskAgentHandoffInputSchema

    async def initialize(
        self, *parameters: str, automatic_seconds: int | None = None
    ) -> "HandoffFixture":
        await super().initialize(*(parameters or ("expected_size_bytes",)))
        original_inputs = self.decision.inputs
        initial_inputs = ModelCallInputs.model_validate(
            {
                **original_inputs.model_dump(),
                "operation": "plan",
                "context": {
                    **original_inputs.context.model_dump(),
                    "purpose": "evaluation",
                    "logical_step": "initial-plan",
                },
                **(
                    {"deadline": datetime.now(UTC) + timedelta(seconds=automatic_seconds)}
                    if automatic_seconds is not None
                    else {}
                ),
            }
        )
        self.decision = plan_request(initial_inputs)
        assert self.decision.cognition.decision is not None
        self.execution_plan = self.plan
        self.plan = self.plan.model_copy(
            update={
                "disposition": "handoff",
                "steps": (),
                "input_requirements": None,
                "requires_approval": False,
                "decision": self.decision.cognition.decision,
            }
        )
        self.open_request = self.open_request.model_copy(
            update={
                "plan_checksum": payload_checksum(self.plan.model_dump(mode="json")),
                "decision": self.decision,
            }
        )
        self.handoff_schema = handoff_input_schema(self.open_request, self.plan)
        self.execution_subject = replace(
            self.subject,
            principal_id=self.decision.inputs.context.actor_principal_id,
            actor_type=ActorType.SERVICE,
        )
        self.reader = SqlTaskInputRevisionReader(
            cast(AuthorizationService, self), self.validator, self
        )
        self.exports: list[UUID] = []
        return self

    async def accepted(
        self, context: str = SYNTHETIC_HANDOFF_CONTEXT[0], *, command_id: UUID | None = None
    ) -> InputRevisionOutcome:
        await self.opener.open(self.open_request)
        identity = command_id or uuid4()
        await self.service.submit_input_revision(
            self.subject,
            task_id=self.task.id,
            round=1,
            command_id=identity,
            review_context=context,
            reason="Synthetic human handoff context",
        )
        result = await self.acceptance.accept(
            InputCommandMessage(
                tenant_id=self.task.tenant_id, task_id=self.task.id, command_id=identity, round=1
            ),
            workflow_id=self.binding.workflow_id,
            run_id=self.binding.run_id,
        )
        assert result.input_revision is not None and result.phase == "completed"
        original = self.decision.inputs
        self.inputs = ModelCallInputs.model_validate(
            {
                **original.model_dump(),
                "context": {
                    **original.context.model_dump(),
                    "input_revision": 2,
                    "input_digest": result.input_revision.input_digest,
                    "logical_step": "input-plan-2",
                },
                "deadline": datetime.now(UTC) + timedelta(seconds=60),
            }
        )
        return result.input_revision

    async def verify_revision_export(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs | ModelCallRequest,
        revision_id: UUID,
    ) -> None:
        assert subject == self.execution_subject and request == self.inputs
        assert session is cast(AsyncSession, self)
        self.exports.append(revision_id)

    def add(self, row: Any) -> None:
        created_at = row.created_at if isinstance(row, InputRevision) else None
        super().add(row)
        if isinstance(row, InputRevision) and created_at is not None:
            row.created_at = created_at

    async def close_owned_inputs(self, request: TaskWorkflowInput) -> None:
        # Qualification/projection/output remain explicit ports in the native probe;
        # owned-input compensation itself executes the actual production component.
        manifest = TaskAgentInputManifest.model_validate(self.task.input_manifest)
        actor = next(p for p in self.rows[Principal] if p.id == manifest.execution_principal_id)
        context = TaskAgentControlContext(
            self.task,
            self.rows[EmployeeRelease][0],
            DigitalEmployee(
                id=manifest.employee_id,
                tenant_id=self.task.tenant_id,
                principal_id=actor.id,
                status="active",
            ),
            actor,
            TenantMembership(
                id=self.actor.membership_id,
                tenant_id=self.task.tenant_id,
                principal_id=actor.id,
                status="active",
            ),
            manifest,
            self.rows[WorkflowExecutionChain][0],
            self.rows[WorkflowExecutionRun][0],
        )
        store = SqlTaskAgentControlStore(
            cast(async_sessionmaker[AsyncSession], self),
            cast(AuthorizationService, self),
            self.d.checker._artifacts,
        )
        async with self.begin():
            await store._close_inputs(cast(AsyncSession, self), context, request)
