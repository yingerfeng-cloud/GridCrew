"""A bounded dispatch fact, separate from admission, output and Task completion."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import AssetVersionContract, Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.platform_skills import FileInspectionInput
from gridcrew_contracts.task_agent import TaskAgentNativeAttempt

FILE_TOOL_BINDING: Literal["gridcrew.m3.artifact.inspect.tool.v1"] = (
    "gridcrew.m3.artifact.inspect.tool.v1"
)


class FileToolDispatchDocument(FrozenContract):
    registration_id: UUID
    attempt_id: UUID
    task_id: UUID
    capability: AssetVersionContract
    binding_id: Literal["gridcrew.m3.artifact.inspect.tool.v1"] = FILE_TOOL_BINDING
    request_checksum: Checksum
    release_checksum: Checksum
    parameter_checksum: Checksum
    implementation_digest: Checksum
    output_schema_checksum: Checksum
    parameters: FileInspectionInput = Field(repr=False)
    native_attempt: TaskAgentNativeAttempt
    actor_principal_id: UUID
    timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=300)]
    dispatched_at: AwareDatetime
    read_authorization_protocol: Literal["gridcrew.file_tool.read.v1"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def concrete_tool(self) -> Self:
        for name in ("registration_id", "attempt_id", "task_id", "actor_principal_id"):
            non_nil_uuid(getattr(self, name), name)
        if self.capability.kind != "tool":
            raise ValueError("A file dispatch requires a concrete Tool")
        return self
