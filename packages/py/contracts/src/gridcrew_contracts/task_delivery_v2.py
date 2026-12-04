"""Additive delivery body for actual document facts; the v1 wire contract stays intact."""

from typing import Annotated, Literal, Self
from uuid import UUID

from gridcrew_domain.assembly import payload_checksum
from pydantic import Field, TypeAdapter, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    non_nil_uuid,
)
from gridcrew_contracts.document_facts import DocumentFactsOutput
from gridcrew_contracts.task_agent import TaskAgentPlan, TaskAgentReceipt
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_contracts.task_delivery import TaskAgentDeliveryDocument, TaskDeliveredStep
from gridcrew_contracts.task_delivery_v3 import TaskAgentDeliveryDocumentV3

TASK_DELIVERY_V2_SOURCE: Literal["gridcrew.task.agent.delivery.v2"] = (
    "gridcrew.task.agent.delivery.v2"
)


class DeliveredDocumentFacts(FrozenContract):
    kind: Literal["document_facts"] = "document_facts"
    facts: DocumentFactsOutput


class TaskDeliveredFactStep(FrozenContract):
    receipt: TaskAgentReceipt
    depends_on: tuple[LogicalKey, ...] = Field(max_length=7)
    result: DeliveredDocumentFacts

    @model_validator(mode="after")
    def typed_result(self) -> Self:
        if (
            self.receipt.capability.kind != "skill"
            or tuple(sorted(set(self.depends_on))) != self.depends_on
        ):
            raise ValueError("Document facts require their exact Skill and dependencies")
        return self


class TaskAgentDeliveryDocumentV2(FrozenContract):
    profile: Literal["gridcrew.task.agent.delivery.v2"] = TASK_DELIVERY_V2_SOURCE
    scope: AssetScopeContract
    task_id: UUID
    release: AssetVersionContract
    input_revision: Annotated[int, Field(strict=True, ge=1)]
    run_generation: Annotated[int, Field(strict=True, ge=1)]
    request_checksum: Checksum
    plan: TaskAgentPlan
    results: tuple[TaskDeliveredStep | TaskDeliveredFactStep, ...] = Field(
        min_length=1, max_length=8
    )
    tool_operations: Annotated[int, Field(strict=True, ge=0, le=4)]
    approval: TaskAgentApprovalExecution | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def exact_complete_plan(self) -> Self:
        non_nil_uuid(self.task_id, "task_id")
        planned = {s.step_key: s for s in self.plan.steps}
        keys = tuple(r.receipt.step_key for r in self.results)
        identity = self.plan.decision.identity
        if (
            not any(isinstance(r, TaskDeliveredFactStep) for r in self.results)
            or self.release.kind != "employee_release"
            or self.release.scope.tenant_id != self.scope.tenant_id
            or self.release.scope.organization_id not in {None, self.scope.organization_id}
            or self.release.scope.workspace_id not in {None, self.scope.workspace_id}
            or (
                self.approval is None
                and (self.plan.disposition != "execute" or self.plan.requires_approval)
            )
            or (
                self.approval is not None
                and (
                    self.plan.disposition not in {"execute", "request_approval"}
                    or self.approval.plan_checksum
                    != payload_checksum(self.plan.model_dump(mode="json"))
                )
            )
            or (identity.release_checksum, identity.input_revision, identity.run_generation)
            != (self.release.checksum, self.input_revision, self.run_generation)
            or keys != tuple(sorted(planned))
            or len({r.receipt.execution_id for r in self.results}) != len(self.results)
            or self.tool_operations != sum(r.receipt.tool_operations for r in self.results)
        ):
            raise ValueError("Delivery v2 differs from its complete fixed execution")
        for result in self.results:
            step = planned[result.receipt.step_key]
            if (
                result.receipt.capability,
                result.receipt.tool_operations,
                result.depends_on,
            ) != (step.capability, step.tool_operations, tuple(sorted(step.depends_on))):
                raise ValueError("Delivery v2 result differs from its exact planned step")
        return self


type DeliveryDocument = (
    TaskAgentDeliveryDocument | TaskAgentDeliveryDocumentV2 | TaskAgentDeliveryDocumentV3
)
_DOCUMENTS: TypeAdapter[DeliveryDocument] = TypeAdapter(
    Annotated[DeliveryDocument, Field(discriminator="profile")]
)


def parse_task_delivery(raw: bytes) -> DeliveryDocument:
    return _DOCUMENTS.validate_json(raw, strict=True)
