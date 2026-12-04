"""Bounded human review of a recorded subject; not a live execution or approval grant."""

from typing import Annotated, Literal, Self
from uuid import UUID

from gridcrew_domain.assembly import payload_checksum
from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey, PayloadReference
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent_approval import (
    Risk,
    TaskAgentApprovalParameters,
    TaskAgentApprovalSubject,
)


class ApprovalReviewSource(FrozenContract):
    reference: PayloadReference
    title: Annotated[str, Field(min_length=1, max_length=512)]
    size_bytes: Annotated[int, Field(strict=True, ge=1)]
    media_type: Annotated[str, Field(min_length=1, max_length=128)]


class ApprovalReviewCapability(FrozenContract):
    step_key: LogicalKey
    name: Annotated[str, Field(min_length=1, max_length=256)]
    status: Literal["active", "disabled"]


class TaskAgentApprovalReview(FrozenContract):
    profile: Literal["gridcrew.task.agent.approval-review.v1"] = (
        "gridcrew.task.agent.approval-review.v1"
    )
    approval_id: UUID
    task_id: UUID
    round: Annotated[int, Field(strict=True, ge=1, le=6)]
    subject_digest: Checksum
    document_checksum: Checksum
    prepared_at: AwareDatetime
    input_status: Literal["current", "superseded"]
    current_task_risk_level: Risk
    subject: TaskAgentApprovalSubject
    parameters: tuple[TaskAgentApprovalParameters, ...] = Field(min_length=1, max_length=8)
    sources: tuple[ApprovalReviewSource, ...] = Field(min_length=1, max_length=64)
    capabilities: tuple[ApprovalReviewCapability, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def exact_recorded_projection(self) -> Self:
        if (
            self.task_id != self.subject.task_id
            or tuple(v.reference for v in self.sources) != self.subject.sources
            or tuple(v.step_key for v in self.parameters)
            != tuple(s.step_key for s in self.subject.steps)
            or tuple(v.step_key for v in self.capabilities)
            != tuple(s.step_key for s in self.subject.steps)
            or any(
                payload_checksum(decode_json(v.parameters_json.encode(), max_bytes=16384))
                != step.parameters_checksum
                for v, step in zip(self.parameters, self.subject.steps, strict=True)
            )
        ):
            raise ValueError("Approval review differs from its exact recorded subject")
        if len(assembly_bytes(self.model_dump(mode="json"))) > 262144:
            raise ValueError("Approval review exceeds its bounded private response")
        return self
