"""Native-bound handoff preparation and accepted human command references."""

import hashlib
from typing import Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.model_execution import ModelExecutionBinding, NativeReference
from gridcrew_contracts.task_agent import TaskAgentPlan
from gridcrew_contracts.task_agent_handoff_values import TaskAgentHandoffInputSchema
from gridcrew_contracts.task_agent_input_opening import (
    TaskAgentInputOpenRequest,
    task_agent_input_open_checksum,
)
from gridcrew_contracts.task_commands import InputRevisionOutcome

HANDOFF_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew.task.agent.handoff.v1")


def handoff_operation_id(tenant_id: UUID, task_id: UUID, input_round: int) -> UUID:
    return uuid5(HANDOFF_NAMESPACE, f"{tenant_id}:{task_id}:{input_round}")


def handoff_input_schema(
    request: TaskAgentInputOpenRequest, plan: TaskAgentPlan
) -> TaskAgentHandoffInputSchema:
    c = request.decision.inputs.context
    if (
        plan.disposition != "handoff"
        or request.decision.inputs.operation != "plan"
        or c.logical_step
        != ("initial-plan" if c.input_revision == 1 else f"input-plan-{c.input_revision}")
        or plan.decision != request.decision.cognition.decision
        or plan.steps
        or plan.input_requirements is not None
        or hashlib.sha256(assembly_bytes(plan.model_dump(mode="json"))).hexdigest()
        != request.plan_checksum
    ):
        raise ValueError("Handoff requires its exact non-executable checked plan")
    return TaskAgentHandoffInputSchema(
        scope=c.scope,
        task_id=request.decision.task_id,
        release=c.release,
        baseline_input_digest=c.input_digest,
        input_revision=c.input_revision,
        preparation_operation_id=handoff_operation_id(
            c.scope.tenant_id, request.decision.task_id, request.input_round
        ),
        opening_checksum=task_agent_input_open_checksum(request),
        source_decision=plan.decision,
        plan_checksum=request.plan_checksum,
    )


class TaskAgentHandoffDocument(FrozenContract):
    profile: Literal["gridcrew.task.agent.handoff.v1"] = "gridcrew.task.agent.handoff.v1"
    request: TaskAgentInputOpenRequest
    plan: TaskAgentPlan
    binding: ModelExecutionBinding
    prepared_at: AwareDatetime

    @model_validator(mode="after")
    def exact_handoff(self) -> Self:
        c = self.request.decision.inputs.context
        handoff_input_schema(self.request, self.plan)
        if (
            self.binding.run_generation != c.run_generation
            or self.prepared_at >= self.request.decision.inputs.deadline
            or self.prepared_at >= self.request.deadline_at
            or len(assembly_bytes(self.model_dump(mode="json"))) > 262144
        ):
            raise ValueError("Handoff preparation cannot replace its original native Task")
        return self


class TaskAgentHandoffResolution(FrozenContract):
    profile: Literal["gridcrew.task.agent.handoff-resolution.v1"] = (
        "gridcrew.task.agent.handoff-resolution.v1"
    )
    input_schema: TaskAgentHandoffInputSchema
    preparation_checksum: Checksum
    command_id: UUID
    command_payload_checksum: Checksum
    context_checksum: Checksum
    revision: InputRevisionOutcome
    run_id: NativeReference
    accepted_at: AwareDatetime

    @model_validator(mode="after")
    def fixed_resolution(self) -> Self:
        non_nil_uuid(self.command_id, "command_id")
        for value in (
            self.revision.request_id,
            self.revision.revision_id,
            self.revision.submitted_by,
        ):
            non_nil_uuid(value, "input_revision_reference")
        if self.revision.round != self.input_schema.input_revision or self.revision.revision != 1:
            raise ValueError("Handoff resolution must append exactly one original input revision")
        return self
