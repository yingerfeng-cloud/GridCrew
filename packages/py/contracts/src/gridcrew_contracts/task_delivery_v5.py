"""Independent delivery body containing actual source-grounded reconciliation results."""

from typing import Annotated, Literal, Self
from uuid import UUID

from gridcrew_domain.assembly import payload_checksum
from pydantic import Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    non_nil_uuid,
)
from gridcrew_contracts.delivery_review import DeliveryReviewOutput
from gridcrew_contracts.document_facts import DocumentFactsOutput
from gridcrew_contracts.file_inspection_v3 import FileInspectionOutputV3, FileVerificationOutputV3
from gridcrew_contracts.task_agent import TaskAgentPlan, TaskAgentReceipt
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_contracts.task_delivery import DeliveredFacts
from gridcrew_contracts.task_delivery_v3 import (
    DeliveredFileInspectionV2,
    DeliveredFileVerificationV2,
)

TASK_DELIVERY_V5_SOURCE: Literal["gridcrew.task.agent.delivery.v5"] = (
    "gridcrew.task.agent.delivery.v5"
)


class DeliveredDocumentFacts(FrozenContract):
    kind: Literal["document_facts"] = "document_facts"
    facts: DocumentFactsOutput


class DeliveredFileInspectionV3(FrozenContract):
    kind: Literal["file_inspection_v3"] = "file_inspection_v3"
    facts: FileInspectionOutputV3


class DeliveredFileVerificationV3(FrozenContract):
    kind: Literal["file_verification_v3"] = "file_verification_v3"
    facts: FileVerificationOutputV3


class DeliveredDeliveryReview(FrozenContract):
    kind: Literal["delivery_review"] = "delivery_review"
    facts: DeliveryReviewOutput


class TaskDeliveredStepV5(FrozenContract):
    receipt: TaskAgentReceipt
    depends_on: tuple[LogicalKey, ...] = Field(max_length=7)
    result: Annotated[
        DeliveredFacts
        | DeliveredDocumentFacts
        | DeliveredFileInspectionV2
        | DeliveredFileVerificationV2
        | DeliveredFileInspectionV3
        | DeliveredFileVerificationV3
        | DeliveredDeliveryReview,
        Field(discriminator="kind"),
    ]

    @model_validator(mode="after")
    def typed_result(self) -> Self:
        expected = (
            "tool"
            if self.result.kind
            in {
                "file_inspection",
                "file_inspection_v2",
                "file_inspection_v3",
                "document_read",
                "document_publication",
            }
            else "skill"
        )
        if (
            self.receipt.capability.kind != expected
            or tuple(sorted(set(self.depends_on))) != self.depends_on
        ):
            raise ValueError("Delivery V5 facts require their exact capability and dependencies")
        return self


class TaskAgentDeliveryDocumentV5(FrozenContract):
    profile: Literal["gridcrew.task.agent.delivery.v5"] = TASK_DELIVERY_V5_SOURCE
    scope: AssetScopeContract
    task_id: UUID
    release: AssetVersionContract
    input_revision: Annotated[int, Field(strict=True, ge=1)]
    run_generation: Annotated[int, Field(strict=True, ge=1)]
    request_checksum: Checksum
    plan: TaskAgentPlan
    results: tuple[TaskDeliveredStepV5, ...] = Field(min_length=1, max_length=8)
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
            not any(r.result.kind == "delivery_review" for r in self.results)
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
            raise ValueError("Delivery v5 differs from its complete fixed execution")
        for result in self.results:
            step = planned[result.receipt.step_key]
            if (
                result.receipt.capability,
                result.receipt.tool_operations,
                result.depends_on,
            ) != (step.capability, step.tool_operations, tuple(sorted(step.depends_on))):
                raise ValueError("Delivery v5 result differs from its exact planned step")
        return self
