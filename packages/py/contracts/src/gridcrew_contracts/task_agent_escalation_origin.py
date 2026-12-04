"""Reference-only provenance for the one governed escalation of a human round."""

from datetime import timedelta
from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.model_execution import NativeReference


class TaskAgentEscalationOrigin(FrozenContract):
    profile: Literal["gridcrew.task.agent.approval-escalation-origin.v1"] = (
        "gridcrew.task.agent.approval-escalation-origin.v1"
    )
    source_operation_id: UUID
    source_document_checksum: Checksum
    source_subject_digest: Checksum
    source_child_workflow_id: NativeReference
    source_child_run_id: NativeReference
    timeout_command_id: UUID
    timeout_actor_id: UUID
    timeout_outcome_checksum: Checksum
    source_deadline_at: AwareDatetime
    timed_out_at: AwareDatetime
    original_deadline: AwareDatetime
    paused_at: AwareDatetime
    selected_at: AwareDatetime

    @property
    def remaining_microseconds(self) -> int:
        return (self.original_deadline - self.paused_at) // timedelta(microseconds=1)

    @model_validator(mode="after")
    def original_wait(self) -> Self:
        for value in (self.source_operation_id, self.timeout_command_id, self.timeout_actor_id):
            non_nil_uuid(value, "escalation_source_identity")
        if (
            not self.paused_at < self.source_deadline_at <= self.timed_out_at <= self.selected_at
            or not 1 <= self.remaining_microseconds <= 300_000_000
            or len(assembly_bytes(self.model_dump(mode="json"))) > 4096
        ):
            raise ValueError("Escalation must preserve its completed first human wait and credit")
        return self
