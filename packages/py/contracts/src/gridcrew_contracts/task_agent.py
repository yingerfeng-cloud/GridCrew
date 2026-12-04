"""Reference-only Task orchestration facts; none grant tool or publication permission."""

import hashlib
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.assembly import (
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    PayloadReference,
    non_nil_uuid,
)
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_execution import ModelExecutionBinding, NativeReference
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment

type TaskAgentReadExecutionProfile = Literal["gridcrew.task.parallel-reads.v1"]
READ_EXECUTION_PROFILE: TaskAgentReadExecutionProfile = "gridcrew.task.parallel-reads.v1"


class TaskAgentBootstrap(FrozenContract):
    schema_version: Literal[1] = 1
    inputs: ModelCallInputs
    capabilities: tuple[AssetVersionContract, ...] = Field(min_length=1, max_length=64)
    max_steps: Annotated[int, Field(strict=True, ge=1, le=8)] = 8
    max_tool_operations: Annotated[int, Field(strict=True, ge=1, le=4)] = 4
    max_automatic_seconds: Annotated[int, Field(strict=True, ge=1, le=300)] = 300
    require_approval: Annotated[bool, Field(strict=True)] = False
    human_approval: TaskAgentHumanAssignment | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    preparation_operation_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def fixed_capabilities(self) -> Self:
        ids = [(r.kind, r.object_id) for r in self.capabilities]
        if self.preparation_operation_id is not None:
            non_nil_uuid(self.preparation_operation_id, "preparation_operation_id")
        c = self.inputs.context
        if (
            c.owner_type != "task"
            or len(set(ids)) != len(ids)
            or any(
                r.kind not in {"skill", "tool"}
                or r.scope.tenant_id != c.scope.tenant_id
                or r.scope.organization_id not in {None, c.scope.organization_id}
                or r.scope.workspace_id not in {None, c.scope.workspace_id}
                for r in self.capabilities
            )
        ):
            raise ValueError("Task capabilities must be fixed, unique and in the input tenant")
        return self


class TaskAgentDecisionRequest(FrozenContract):
    """Current native Task plus exact cognition refs, never a client decision body."""

    tenant_id: UUID
    task_id: UUID
    inputs: ModelCallInputs
    cognition: CognitiveStepResult
    read_execution_profile: TaskAgentReadExecutionProfile | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def exact_candidate(self) -> Self:
        c, decision = self.inputs.context, self.cognition.decision
        if (self.tenant_id, self.task_id) != (
            c.scope.tenant_id,
            c.owner_id,
        ) or c.owner_type != "task":
            raise ValueError("Task decision request belongs to another execution owner")
        if decision is None or decision.result != "checked_candidate":
            raise ValueError("Task dispatch requires its checked candidate Evidence")
        identity = decision.identity
        if identity.context_checksum != hashlib.sha256(
            assembly_bytes(c.model_dump(mode="json"))
        ).hexdigest() or (
            identity.release_checksum,
            identity.input_digest,
            identity.input_revision,
            identity.run_generation,
        ) != (c.release.checksum, c.input_digest, c.input_revision, c.run_generation):
            raise ValueError("Task candidate belongs to another fixed cognition context")
        return self


def task_plan_request_checksum(request: TaskAgentDecisionRequest) -> str:
    return hashlib.sha256(assembly_bytes(request.model_dump(mode="json"))).hexdigest()


class TaskAgentPlanAdmission(FrozenContract):
    """Native Query fact for one pending plan read, without model text or permission flags."""

    request_checksum: Checksum
    activity_id: NativeReference
    workflow_build_id: NativeReference
    run_generation: Annotated[int, Field(strict=True, ge=1)]
    deadline: AwareDatetime
    cancel_requested: Annotated[bool, Field(strict=True)]


class TaskAgentStep(FrozenContract):
    step_key: LogicalKey
    capability: AssetVersionContract
    depends_on: tuple[LogicalKey, ...] = Field(default=(), max_length=7)
    tool_operations: Annotated[int, Field(strict=True, ge=0, le=4)]

    @model_validator(mode="after")
    def typed_step(self) -> Self:
        if self.capability.kind not in {"skill", "tool"} or len(set(self.depends_on)) != len(
            self.depends_on
        ):
            raise ValueError("Task step requires a typed capability and unique dependencies")
        return self


class TaskAgentInputRequirement(FrozenContract):
    """Server-checked parameter identity, without model text or an execution permit."""

    step_key: LogicalKey
    capability: AssetVersionContract
    parameter: LogicalKey
    input_schema_checksum: Checksum
    parameter_schema_checksum: Checksum

    @model_validator(mode="after")
    def typed_capability(self) -> Self:
        if self.capability.kind not in {"skill", "tool"}:
            raise ValueError("Missing Task input requires a typed capability")
        return self


class TaskAgentPreviewRequirement(FrozenContract):
    """Checked write-step identity only; no preview outcome or write permission."""

    step_key: LogicalKey
    capability: AssetVersionContract
    binding_id: LogicalKey
    input_schema_checksum: Checksum

    @model_validator(mode="after")
    def concrete_tool(self) -> Self:
        if self.capability.kind != "tool":
            raise ValueError("A preview requirement must name its actual external Tool")
        return self


class TaskAgentPlan(FrozenContract):
    schema_version: Literal[1] = 1
    decision: AgentDecisionEvidenceReference
    disposition: Literal["execute", "request_input", "request_approval", "handoff", "refuse"]
    requires_approval: Annotated[bool, Field(strict=True)]
    steps: tuple[TaskAgentStep, ...] = Field(default=(), max_length=8)
    # Earlier M3 History has no missing-parameter projection. Absence means unknown,
    # not an empty list or permission to execute; preserve its original wire bytes.
    input_requirements: tuple[TaskAgentInputRequirement, ...] | None = Field(
        default=None, min_length=1, max_length=8, exclude_if=lambda value: value is None
    )
    preview_requirements: tuple[TaskAgentPreviewRequirement, ...] | None = Field(
        default=None, min_length=1, max_length=4, exclude_if=lambda value: value is None
    )

    read_execution_profile: TaskAgentReadExecutionProfile | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def bounded_dag(self) -> Self:
        if self.decision.result != "checked_candidate":
            raise ValueError("Task plan needs checked decision Evidence")
        if self.disposition == "execute" and not self.steps:
            raise ValueError("Executable Task plan must contain capabilities")
        if self.disposition in {"refuse", "handoff"} and self.steps:
            raise ValueError("Refusal and handoff must not carry executable Task steps")
        if self.input_requirements is not None:
            steps = {s.step_key: s for s in self.steps}
            keys = {(r.step_key, r.parameter) for r in self.input_requirements}
            if (
                self.disposition != "request_input"
                or len(keys) != len(self.input_requirements)
                or any(
                    r.step_key not in steps or r.capability != steps[r.step_key].capability
                    for r in self.input_requirements
                )
            ):
                raise ValueError("Task input requirements must name unique exact planned fields")
        if self.preview_requirements is not None:
            steps = {s.step_key: s for s in self.steps}
            if (
                not self.requires_approval
                or self.disposition not in {"execute", "request_approval", "request_input"}
                or len({r.step_key for r in self.preview_requirements})
                != len(self.preview_requirements)
                or any(
                    r.step_key not in steps or r.capability != steps[r.step_key].capability
                    for r in self.preview_requirements
                )
            ):
                raise ValueError("Preview requirements must name exact planned Tool identities")
        nodes = {s.step_key: set(s.depends_on) for s in self.steps}
        if len(nodes) != len(self.steps) or any(not d <= nodes.keys() for d in nodes.values()):
            raise ValueError("Task plan has duplicate steps or missing dependencies")
        remaining = dict(nodes)
        completed: set[str] = set()
        while remaining:
            ready = {k for k, deps in remaining.items() if deps <= completed}
            if not ready:
                raise ValueError("Task plan contains a dependency cycle")
            completed.update(ready)
            remaining = {k: v for k, v in remaining.items() if k not in ready}
        return self


class TaskAgentReceipt(FrozenContract):
    schema_version: Literal[1] = 1
    execution_id: UUID
    step_key: LogicalKey
    capability: AssetVersionContract
    output: PayloadReference
    evidence_id: UUID
    evidence_checksum: Checksum
    tool_operations: Annotated[int, Field(strict=True, ge=0, le=4)]

    @model_validator(mode="after")
    def concrete_receipt(self) -> Self:
        non_nil_uuid(self.execution_id, "execution_id")
        non_nil_uuid(self.evidence_id, "evidence_id")
        if self.capability.kind not in {"skill", "tool"}:
            raise ValueError("Task capability receipt has the wrong kind")
        return self


class TaskAgentStepRequest(FrozenContract):
    decision: TaskAgentDecisionRequest
    step: TaskAgentStep
    dependencies: tuple[TaskAgentReceipt, ...] = Field(default=(), max_length=7)
    approval: TaskAgentApprovalExecution | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @property
    def execution_deadline(self) -> datetime:
        return self.approval.deadline if self.approval else self.decision.inputs.deadline

    @model_validator(mode="after")
    def exact_dependencies(self) -> Self:
        keys = [r.step_key for r in self.dependencies]
        if len(set(keys)) != len(keys) or set(keys) != set(self.step.depends_on):
            raise ValueError("Task step requires its exact prior capability receipts")
        return self


def task_step_request_checksum(request: TaskAgentStepRequest) -> str:
    return hashlib.sha256(assembly_bytes(request.model_dump(mode="json"))).hexdigest()


type TaskCapabilityQueue = Literal["gridcrew.execution.control.v1", "gridcrew.execution.tool.v1"]


class TaskAgentStepAdmission(TaskAgentPlanAdmission):
    """Native proof of one pending capability step, including its prior receipt refs."""

    task_queue: TaskCapabilityQueue = "gridcrew.execution.control.v1"


class TaskAgentNativeAttempt(FrozenContract):
    """Server-observed identity, without task token or any execution permission flag."""

    binding: ModelExecutionBinding
    activity_id: NativeReference
    attempt: Annotated[int, Field(strict=True, ge=1, le=3)]
    request_checksum: Checksum


class TaskAgentNestedToolRequest(FrozenContract):
    """An internal call of the original planned Skill; never a fabricated Agent plan step."""

    parent: TaskAgentStepRequest
    tool: AssetVersionContract

    @model_validator(mode="after")
    def real_parent_and_tool(self) -> Self:
        if self.parent.step.capability.kind != "skill" or self.tool.kind != "tool":
            raise ValueError("Nested calls require an original Skill step and a concrete Tool")
        return self


class TaskAgentDeliveryRequest(FrozenContract):
    decision: TaskAgentDecisionRequest
    plan: TaskAgentPlan
    receipts: tuple[TaskAgentReceipt, ...] = Field(min_length=1, max_length=8)
    approval: TaskAgentApprovalExecution | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @property
    def execution_deadline(self) -> datetime:
        return self.approval.deadline if self.approval else self.decision.inputs.deadline

    @model_validator(mode="after")
    def completed_plan(self) -> Self:
        if (
            self.plan.decision != self.decision.cognition.decision
            or (
                self.approval is None
                and (self.plan.disposition != "execute" or self.plan.requires_approval)
            )
            or (
                self.approval is not None
                and (
                    self.plan.disposition not in {"execute", "request_approval"}
                    or self.approval.plan_checksum
                    != hashlib.sha256(assembly_bytes(self.plan.model_dump(mode="json"))).hexdigest()
                    or self.approval.original_deadline != self.decision.inputs.deadline
                )
            )
        ):
            raise ValueError("Task delivery requires its exact executable decision plan")
        expected = {s.step_key: s for s in self.plan.steps}
        if (
            len(self.receipts) != len(expected)
            or {r.step_key for r in self.receipts} != set(expected)
            or len({r.execution_id for r in self.receipts}) != len(self.receipts)
            or any(
                (r.capability, r.tool_operations)
                != (expected[r.step_key].capability, expected[r.step_key].tool_operations)
                for r in self.receipts
            )
        ):
            raise ValueError("Task delivery receipts differ from the complete fixed plan")
        return self


def task_delivery_request_checksum(request: TaskAgentDeliveryRequest) -> str:
    return hashlib.sha256(assembly_bytes(request.model_dump(mode="json"))).hexdigest()


class TaskAgentDeliveryAdmission(TaskAgentPlanAdmission):
    """Native proof of the complete plan/receipt set awaiting final delivery."""
