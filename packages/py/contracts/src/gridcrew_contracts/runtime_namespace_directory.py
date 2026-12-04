"""Bounded SDK namespace metadata; never an execution or IAM capability."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import FrozenContract, non_nil_uuid


class RuntimeNamespaceEntry(FrozenContract):
    name: Annotated[str, Field(strict=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,254}$")]
    namespace_id: UUID

    @model_validator(mode="after")
    def concrete_namespace(self) -> Self:
        non_nil_uuid(self.namespace_id, "namespace_id")
        return self


class RuntimeNamespaceDirectory(FrozenContract):
    profile: Literal["gridcrew.runtime.namespace-directory.v1"] = (
        "gridcrew.runtime.namespace-directory.v1"
    )
    entries: tuple[RuntimeNamespaceEntry, ...] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def unique_names_and_ids(self) -> Self:
        if len({row.name for row in self.entries}) != len(self.entries) or len(
            {row.namespace_id for row in self.entries}
        ) != len(self.entries):
            raise ValueError("Native namespace metadata requires distinct names and IDs")
        return self
