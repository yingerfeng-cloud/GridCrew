"""Small native Agent continuation reference; contains no values or execution grant."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.model_execution import NativeReference


class TaskAgentContinuation(FrozenContract):
    profile: Literal["gridcrew.task.agent.continuation.v1"] = "gridcrew.task.agent.continuation.v1"
    run_generation: Annotated[int, Field(strict=True, ge=2)]
    parent_run_id: NativeReference
    preparation_operation_id: UUID
    preparation_checksum: Checksum
    input_revision: Annotated[int, Field(strict=True, ge=2, le=7)]
    input_digest: Checksum
    deadline: AwareDatetime

    @model_validator(mode="after")
    def exact_reference(self) -> Self:
        non_nil_uuid(self.preparation_operation_id, "preparation_operation_id")
        return self
