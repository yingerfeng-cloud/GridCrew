"""Explicit human disposition of existing publication facts; no new external effect."""

from typing import Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    PayloadReference,
    non_nil_uuid,
)
from gridcrew_contracts.document_publications import DocumentPublicationReceipt

PUBLICATION_RESOLUTION_OPERATION = "task_publication_resolution"
PUBLICATION_RESOLUTION_KIND = "task_publication_resolution_v1"
PUBLICATION_RESOLUTION_SOURCE = "gridcrew.task.publication-resolution.v1"

type PublicationDisposition = Literal["retain_recorded_effect", "accept_unknown_effect"]


class TaskPublicationResolutionSelection(FrozenContract):
    registration_id: UUID
    frame_checksum: Checksum
    disposition: PublicationDisposition

    @model_validator(mode="after")
    def concrete_registration(self) -> Self:
        non_nil_uuid(self.registration_id, "registration_id")
        return self


class TaskPublicationRecoveryView(FrozenContract):
    task_id: UUID
    registration_id: UUID
    publication_operation_id: UUID
    tool: AssetVersionContract
    source: PayloadReference
    effect: Literal["recorded", "unknown"]
    recorded_receipt: DocumentPublicationReceipt | None
    frame_checksum: Checksum


class TaskPublicationResolutionReference(FrozenContract):
    operation_id: UUID
    evidence_id: UUID
    checksum: Checksum
    disposition: PublicationDisposition


class TaskPublicationResolutionDocument(FrozenContract):
    profile: Literal["gridcrew.task.publication-resolution.v1"] = (
        "gridcrew.task.publication-resolution.v1"
    )
    scope: AssetScopeContract
    task_id: UUID
    registration_id: UUID
    publication_operation_id: UUID
    selection: TaskPublicationResolutionSelection
    command_id: UUID
    command_checksum: Checksum
    workflow_id: str = Field(min_length=1, max_length=255)
    run_id: str = Field(min_length=1, max_length=64)
    run_generation: int = Field(strict=True, ge=1)
    operator_principal_id: UUID
    policy_versions: tuple[str, ...] = Field(min_length=1, max_length=128)
    recorded_at: AwareDatetime

    @property
    def operation_id(self) -> UUID:
        return uuid5(self.command_id, "publication-resolution")

    @property
    def evidence_id(self) -> UUID:
        return uuid5(self.operation_id, "evidence")

    @model_validator(mode="after")
    def fixed_disposition(self) -> Self:
        for name in (
            "task_id",
            "registration_id",
            "publication_operation_id",
            "command_id",
            "operator_principal_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        if self.registration_id != self.selection.registration_id:
            raise ValueError("Publication disposition differs from its reviewed registration")
        return self
