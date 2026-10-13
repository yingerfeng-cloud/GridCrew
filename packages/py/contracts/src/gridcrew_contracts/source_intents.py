"""Immutable source-registration authoring inputs and authorized fact projections."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.artifacts import ArtifactUploadView, ArtifactView
from gridcrew_contracts.assembly import FrozenContract, non_nil_uuid
from gridcrew_contracts.platform import WorkspaceView
from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_contracts.source_registrations import SourceRegistrationView

IntentKey = Annotated[str, Field(min_length=1, max_length=119, pattern=r"^[a-zA-Z0-9_.:-]+$")]


class CreateSourceIntent(FrozenContract):
    operation_key: IntentKey
    source_read_id: UUID
    workspace_id: UUID
    business_key: Annotated[str, Field(min_length=1, max_length=128)]
    title: Annotated[str, Field(min_length=1, max_length=512)]

    @model_validator(mode="after")
    def inputs(self) -> Self:
        non_nil_uuid(self.source_read_id, "source_read_id")
        non_nil_uuid(self.workspace_id, "workspace_id")
        if any(not v.strip() or v != v.strip() for v in (self.business_key, self.title)):
            raise ValueError("Registration inputs must be nonblank and trimmed")
        return self


class SourceIntentView(CreateSourceIntent):
    id: UUID
    tenant_id: UUID
    actor_id: UUID
    organization_id: UUID
    purpose: Literal["registry_diagnostic"] = "registry_diagnostic"
    created_at: AwareDatetime


class SourceIntentProgress(FrozenContract):
    intent: SourceIntentView
    source: SourceReadView
    workspace: WorkspaceView
    artifact: ArtifactView | None
    upload: ArtifactUploadView | None
    provenance: SourceRegistrationView | None


class SourceIntentList(FrozenContract):
    items: tuple[SourceIntentProgress, ...]
    has_more: bool
