"""An owned negative projection of a native cancelled child, never an approval decision."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.model_execution import ModelExecutionBinding, NativeReference


class TaskAgentApprovalCancellation(FrozenContract):
    profile: Literal["gridcrew.task.agent.approval-cancellation.v1"] = (
        "gridcrew.task.agent.approval-cancellation.v1"
    )
    tenant_id: UUID
    task_id: UUID
    approval_id: UUID
    round: Annotated[int, Field(strict=True, ge=1, le=6)]
    subject_digest: Checksum
    frame_checksum: Checksum
    preparation_checksum: Checksum
    parent: ModelExecutionBinding
    child_workflow_id: NativeReference
    child_run_id: NativeReference
    operation_id: UUID
    audit_id: UUID
    event_id: UUID
    cancelled_at: AwareDatetime
    recorded_at: AwareDatetime

    @model_validator(mode="after")
    def bounded_negative_fact(self) -> Self:
        for key in ("tenant_id", "task_id", "approval_id", "operation_id", "audit_id", "event_id"):
            non_nil_uuid(getattr(self, key), key)
        if len(assembly_bytes(self.model_dump(mode="json"))) > 4096:
            raise ValueError("Approval cancellation must remain a bounded negative reference")
        return self
