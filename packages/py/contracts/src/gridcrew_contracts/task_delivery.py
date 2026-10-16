"""Bounded final Task facts, distinct from publication Evidence or completion authority."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    non_nil_uuid,
)
from gridcrew_contracts.document_connector import DocumentVersion
from gridcrew_contracts.platform_skills import (
    DocumentCitationOutput,
    FileInspectionOutput,
    FileVerificationOutput,
)
from gridcrew_contracts.task_agent import TaskAgentPlan, TaskAgentReceipt


class DeliveredFileInspection(FrozenContract):
    kind: Literal["file_inspection"] = "file_inspection"
    facts: FileInspectionOutput


class DeliveredFileVerification(FrozenContract):
    kind: Literal["file_verification"] = "file_verification"
    facts: FileVerificationOutput


class DocumentReadFacts(FrozenContract):
    """Exact service facts; the complete source bytes remain in the referenced Tool output."""

    receipt_id: UUID
    service_version: Literal["gridcrew.synthetic-document-service.v1"]
    document_key: LogicalKey
    document_version: DocumentVersion
    checksum: Checksum
    media_type: Literal["text/plain", "application/json"]
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=65536)]
    data_time: AwareDatetime

    @model_validator(mode="after")
    def concrete_service_receipt(self) -> Self:
        non_nil_uuid(self.receipt_id, "receipt_id")
        return self


class DeliveredDocumentRead(FrozenContract):
    kind: Literal["document_read"] = "document_read"
    facts: DocumentReadFacts


class DeliveredDocumentCitation(FrozenContract):
    kind: Literal["document_citation"] = "document_citation"
    facts: DocumentCitationOutput


type DeliveredFacts = Annotated[
    DeliveredFileInspection
    | DeliveredFileVerification
    | DeliveredDocumentRead
    | DeliveredDocumentCitation,
    Field(discriminator="kind"),
]


class TaskDeliveredStep(FrozenContract):
    receipt: TaskAgentReceipt
    depends_on: tuple[LogicalKey, ...] = Field(max_length=7)
    result: DeliveredFacts

    @model_validator(mode="after")
    def typed_result(self) -> Self:
        expected = "tool" if self.result.kind in {"file_inspection", "document_read"} else "skill"
        if self.receipt.capability.kind != expected or tuple(sorted(set(self.depends_on))) != (
            self.depends_on
        ):
            raise ValueError("Delivery facts require their typed capability and exact dependencies")
        return self


class TaskAgentDeliveryDocument(FrozenContract):
    profile: Literal["gridcrew.task.agent.delivery.v1"] = "gridcrew.task.agent.delivery.v1"
    scope: AssetScopeContract
    task_id: UUID
    release: AssetVersionContract
    input_revision: Annotated[int, Field(strict=True, ge=1)]
    run_generation: Annotated[int, Field(strict=True, ge=1)]
    request_checksum: Checksum
    plan: TaskAgentPlan
    results: tuple[TaskDeliveredStep, ...] = Field(min_length=1, max_length=8)
    tool_operations: Annotated[int, Field(strict=True, ge=0, le=4)]

    @model_validator(mode="after")
    def exact_complete_plan(self) -> Self:
        non_nil_uuid(self.task_id, "task_id")
        planned = {s.step_key: s for s in self.plan.steps}
        keys = tuple(r.receipt.step_key for r in self.results)
        identity = self.plan.decision.identity
        if (
            self.release.kind != "employee_release"
            or self.release.scope.tenant_id != self.scope.tenant_id
            or self.release.scope.organization_id not in {None, self.scope.organization_id}
            or self.release.scope.workspace_id not in {None, self.scope.workspace_id}
            or self.plan.disposition != "execute"
            or self.plan.requires_approval
            or (identity.release_checksum, identity.input_revision, identity.run_generation)
            != (self.release.checksum, self.input_revision, self.run_generation)
            or keys != tuple(sorted(planned))
            or len({r.receipt.execution_id for r in self.results}) != len(self.results)
            or self.tool_operations != sum(r.receipt.tool_operations for r in self.results)
        ):
            raise ValueError("Delivery document differs from its fixed complete execution")
        for result in self.results:
            step = planned[result.receipt.step_key]
            if (
                result.receipt.capability,
                result.receipt.tool_operations,
                result.depends_on,
            ) != (step.capability, step.tool_operations, tuple(sorted(step.depends_on))):
                raise ValueError("Delivery result differs from its exact planned step")
        return self
