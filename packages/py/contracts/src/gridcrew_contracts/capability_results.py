"""Bounded capability output provenance; metadata alone is never a real result proof."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, field_validator, model_validator

from gridcrew_contracts.assembly import (
    AssetVersionContract,
    Checksum,
    FrozenContract,
    PayloadReference,
    non_nil_uuid,
)
from gridcrew_contracts.task_agent import TaskAgentNativeAttempt

CAPABILITY_RESULT_KIND = "capability_execution_result_v1"
CAPABILITY_RESULT_SOURCE = "gridcrew.tool-gateway.capability-result.v1"


class CapabilityResultDocument(FrozenContract):
    schema_version: Literal[1] = 1
    kind: Literal["skill_run", "tool_call"]
    registration_id: UUID
    attempt_id: UUID
    task_id: UUID
    capability: AssetVersionContract
    request_checksum: Checksum
    parameter_checksum: Checksum
    implementation_digest: Checksum
    output_schema_checksum: Checksum
    output: PayloadReference
    native_attempt: TaskAgentNativeAttempt
    actor_principal_id: UUID
    collector_principal_id: UUID
    recorded_at: AwareDatetime
    tool_operations: Annotated[int, Field(strict=True, ge=0, le=4)]
    child_result_ids: tuple[UUID, ...] = Field(default=(), max_length=4)

    @field_validator("schema_version", mode="before")
    @classmethod
    def strict_schema_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("Capability result schema version must be an integer")
        return value

    @model_validator(mode="after")
    def concrete_graph(self) -> Self:
        for name in (
            "registration_id",
            "attempt_id",
            "task_id",
            "actor_principal_id",
            "collector_principal_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        if len(set(self.child_result_ids)) != len(self.child_result_ids):
            raise ValueError("Capability children must be unique actual results")
        for identity in self.child_result_ids:
            non_nil_uuid(identity, "child_result_id")
        if self.kind == "tool_call":
            if self.capability.kind != "tool" or self.child_result_ids or self.tool_operations != 1:
                raise ValueError("A Tool result must describe its one concrete Tool operation")
        elif self.capability.kind != "skill" or len(self.child_result_ids) != self.tool_operations:
            raise ValueError("A Skill result must reference its declared concrete Tool results")
        return self
