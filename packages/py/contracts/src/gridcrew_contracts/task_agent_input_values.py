"""Bounded human input facts, separate from model proposals and execution permits."""

import json
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    PositiveInteger,
    non_nil_uuid,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent import TaskAgentInputRequirement


class TaskAgentInputValue(FrozenContract):
    step_key: LogicalKey
    parameter: LogicalKey
    value_json: Annotated[str, Field(min_length=1, max_length=8192, repr=False)]

    @field_validator("value_json")
    @classmethod
    def bounded_json(cls, value: str) -> str:
        parsed = decode_json(value, max_bytes=4096, max_depth=8, max_nodes=256)
        return json.dumps(
            parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )


class TaskAgentInputValues(FrozenContract):
    schema_version: Literal[2] = 2
    fields: tuple[TaskAgentInputValue, ...] = Field(min_length=1, max_length=8)

    @field_validator("fields")
    @classmethod
    def unique_sorted_fields(
        cls, value: tuple[TaskAgentInputValue, ...]
    ) -> tuple[TaskAgentInputValue, ...]:
        if len({(item.step_key, item.parameter) for item in value}) != len(value):
            raise ValueError("Duplicate Task input fields")
        return tuple(sorted(value, key=lambda item: (item.step_key, item.parameter)))


class TaskAgentInputRequestSchema(FrozenContract):
    """Server request descriptor; contains no private model text or caller-provided schema."""

    profile: Literal["gridcrew.task.agent.input-request.v1"] = (
        "gridcrew.task.agent.input-request.v1"
    )
    scope: AssetScopeContract
    task_id: UUID
    release: AssetVersionContract
    baseline_input_digest: Checksum
    input_revision: PositiveInteger
    requirements: tuple[TaskAgentInputRequirement, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def fixed_task_fields(self) -> Self:
        non_nil_uuid(self.task_id, "task_id")
        if (
            self.scope.organization_id is None
            or self.scope.workspace_id is None
            or self.release.kind != "employee_release"
            or len({(r.step_key, r.parameter) for r in self.requirements}) != len(self.requirements)
            or any(
                ref.scope.tenant_id != self.scope.tenant_id
                or ref.scope.organization_id not in {None, self.scope.organization_id}
                or ref.scope.workspace_id not in {None, self.scope.workspace_id}
                for ref in (self.release, *(r.capability for r in self.requirements))
            )
        ):
            raise ValueError("Task input fields require unique fixed references in one Task scope")
        return self
