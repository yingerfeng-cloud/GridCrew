"""Actual opening writer/typed plan; SQL, IAM, native and stored-plan ports are doubles."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from gridcrew_application import ActorContext, AuthorizationDecision, AuthorizationService
from gridcrew_application.agent_decisions import decision_identity
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_application.model_execution import NativeTaskAgentPlanVerifier
from gridcrew_application.task_agent_plans import task_agent_input_schema, task_agent_plan
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest, TaskAgentPlan
from gridcrew_contracts.task_agent_input_opening import TaskAgentInputOpenRequest
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import (
    InputRequest,
    Principal,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_agent_input_opening import SqlTaskAgentInputOpener
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader
from gridcrew_temporal_workflows.constants import TASK_WORKFLOW_NAME, TASK_WORKFLOW_TASK_QUEUE
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_task_input_values import InputValueFixture
from tests.fixtures.m3_task_plan import plan_request


class PlanSource:
    def __init__(
        self, f: "InputOpeningFixture", native: NativeTaskAgentPlanVerifier | None = None
    ) -> None:
        self.f, self.native = f, native

    def with_native(self, native: NativeTaskAgentPlanVerifier) -> "PlanSource":
        return PlanSource(self.f, native)

    async def read(self, request: TaskAgentDecisionRequest) -> TaskAgentPlan:
        assert self.native is not None and request == self.f.decision
        await self.native.verify(self.f.binding, request)
        return self.f.plan


class InputOpeningFixture(InputValueFixture):
    async def initialize(self, *parameters: str) -> "InputOpeningFixture":
        await super().initialize(*parameters)
        manifest = TaskAgentInputManifest(
            purpose="evaluation",
            employee_id=self.d.m.release.employee_id,
            execution_principal_id=self.d.m.request.context.actor_principal_id,
            evaluation_context_id=self.d.m.request.context.owner_id,
            goal_input=self.d.m.references[0],
            sources=self.d.m.references[1:],
        )
        digest = payload_checksum(manifest.model_dump(mode="json"))
        self.task.input_manifest, self.task.input_digest = manifest.model_dump(mode="json"), digest
        old = self.d.m.request
        inputs = ModelCallInputs.model_validate(
            {
                **old.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"}),
                "context": {**old.context.model_dump(), "input_digest": digest},
            }
        )
        self.d.m.request = ModelCallRequest(
            **inputs.model_dump(),
            call_key=model_call_key(inputs),
            request_hash=model_request_hash(inputs),
            budget_reservation_id=old.budget_reservation_id,
        )
        self.d.decision["identity"] = decision_identity(inputs).model_dump(mode="json")
        checked = await self.d.check()
        self.decision = plan_request(inputs)
        assert self.decision.cognition.decision is not None
        self.plan = task_agent_plan(self.decision.cognition.decision, checked)
        self.schema = task_agent_input_schema(self.decision, self.plan)
        chain, run = self.rows[WorkflowExecutionChain][0], self.rows[WorkflowExecutionRun][0]
        chain.namespace, chain.workflow_type, chain.task_queue, chain.worker_build_id = (
            "software",
            TASK_WORKFLOW_NAME,
            TASK_WORKFLOW_TASK_QUEUE,
            "software-build",
        )
        run.worker_build_id = chain.worker_build_id
        self.binding = ModelExecutionBinding(
            namespace="software",
            workflow_id=chain.workflow_id,
            run_id=chain.current_run_id,
            run_generation=1,
            workflow_type=TASK_WORKFLOW_NAME,
            workflow_task_queue=TASK_WORKFLOW_TASK_QUEUE,
            workflow_build_id=chain.worker_build_id,
        )
        self.rows[Principal].append(
            Principal(id=inputs.context.actor_principal_id, actor_type="service", status="active")
        )
        self.rows[InputRequest] = []
        self.open_request = TaskAgentInputOpenRequest(
            decision=self.decision,
            plan_checksum=payload_checksum(self.plan.model_dump(mode="json")),
            input_round=1,
            assignee_principal_id=self.subject.principal_id,
            deadline_at=datetime.now(UTC) + timedelta(hours=23),
            correlation_id=self.subject.correlation_id,
            trace_id=self.subject.trace_id,
        )
        self.native_checks = 0
        self.deny_native_at = 0
        self.denied_action: str | None = None
        self.plan_source = PlanSource(self)
        self.opener = SqlTaskAgentInputOpener(
            cast(async_sessionmaker[AsyncSession], self),
            cast(SqlTaskAgentPlanReader, self.plan_source),
            self,
            cast(AuthorizationService, self),
        )
        return self

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentInputOpenRequest
    ) -> None:
        assert binding == self.binding and request == self.open_request
        self.native_checks += 1
        if self.native_checks == self.deny_native_at:
            raise ModelExecutionProofRejected("synthetic.input.open.cancelled")

    async def authorize(self, **kw: Any) -> tuple[ActorContext, AuthorizationDecision]:
        actor_type = kw["actor_type"]
        actor = replace(self.actor, principal_id=kw["principal_id"], actor_type=actor_type)
        action = kw["request"].action
        allowed = action != self.denied_action
        return actor, AuthorizationDecision(allowed, (f"synthetic:{actor_type.value}",), "software")
