"""Reference-only resumption after an accepted human input; no deadline or budget grant."""

import hashlib
from datetime import timedelta
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_contracts.task_agent import TaskAgentBootstrap, TaskAgentPlanAdmission
from gridcrew_contracts.task_agent_preparation_snapshot import TaskAgentPreparationSnapshot
from gridcrew_contracts.task_commands import InputRevisionOutcome


class TaskAgentResumeRequest(FrozenContract):
    request: TaskWorkflowInput
    previous: TaskAgentBootstrap
    revision: InputRevisionOutcome
    paused_at: AwareDatetime
    resumed_at: AwareDatetime
    remaining_microseconds: Annotated[int, Field(strict=True, ge=1, le=300_000_000)]
    deadline: AwareDatetime

    @model_validator(mode="after")
    def exact_checkpoint(self) -> Self:
        c = self.previous.inputs.context
        if (
            (self.request.tenant_id, self.request.task_id) != (c.scope.tenant_id, c.owner_id)
            or self.request.run_generation != c.run_generation
            or self.request.continuation is not None
            or self.previous.inputs.operation != "plan"
            or c.logical_step
            != ("initial-plan" if c.input_revision == 1 else f"input-plan-{c.input_revision}")
            or not 1 <= c.input_revision <= 6
            or self.revision.round != c.input_revision
            or self.revision.revision != 1
            or not all(
                ref.int
                for ref in (
                    self.revision.request_id,
                    self.revision.revision_id,
                    self.revision.submitted_by,
                )
            )
            or self.resumed_at < self.paused_at
            or self.remaining_microseconds
            != (self.previous.inputs.deadline - self.paused_at) // timedelta(microseconds=1)
            or self.remaining_microseconds > self.previous.max_automatic_seconds * 1_000_000
            or self.deadline
            != self.resumed_at + timedelta(microseconds=self.remaining_microseconds)
        ):
            raise ValueError(
                "Resume must preserve its original Task input and automatic time credit"
            )
        return self

    def validate_bootstrap(self, bootstrap: TaskAgentBootstrap) -> None:
        old, new, r = self.previous, bootstrap, self
        c, n = old.inputs.context, new.inputs.context
        if (
            new.inputs.deadline != r.deadline
            or new.inputs.operation != "plan"
            or n
            != c.model_copy(
                update={
                    "input_revision": c.input_revision + 1,
                    "input_digest": r.revision.input_digest,
                    "logical_step": f"input-plan-{c.input_revision + 1}",
                }
            )
            or new.inputs.policy != old.inputs.policy
            or new.inputs.output_contract != old.inputs.output_contract
            or new.human_approval != old.human_approval
            or len(set(new.inputs.input_references)) != len(new.inputs.input_references)
            or not set(old.inputs.input_references) <= set(new.inputs.input_references)
            or (new.inputs.max_input_tokens, new.inputs.max_output_tokens)
            != (old.inputs.max_input_tokens, old.inputs.max_output_tokens)
            or (new.capabilities, new.max_steps, new.max_tool_operations, new.require_approval)
            != (old.capabilities, old.max_steps, old.max_tool_operations, old.require_approval)
            or new.max_automatic_seconds != (r.remaining_microseconds + 999_999) // 1_000_000
        ):
            raise ValueError(
                "Resume preparation cannot replace original capabilities or time credit"
            )


def task_agent_resume_checksum(request: TaskAgentResumeRequest) -> str:
    return hashlib.sha256(assembly_bytes(request.model_dump(mode="json"))).hexdigest()


class TaskAgentResumeAdmission(TaskAgentPlanAdmission):
    pass


class TaskAgentResumeDocument(FrozenContract):
    profile: Literal["gridcrew.task.agent.resume.v1"] = "gridcrew.task.agent.resume.v1"
    request: TaskAgentResumeRequest
    previous_preparation_checksum: Checksum
    bootstrap: TaskAgentBootstrap
    native_snapshot: TaskAgentPreparationSnapshot | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )

    @model_validator(mode="after")
    def no_reset(self) -> Self:
        self.request.validate_bootstrap(self.bootstrap)
        if self.native_snapshot is not None and (
            self.native_snapshot.request != self.request.request
            or self.native_snapshot.result.agent != self.bootstrap
        ):
            raise ValueError("Resume preparation snapshot differs from its original request")
        return self
