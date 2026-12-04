"""Registered dataset metadata; source verification and evaluation verdicts are server concerns."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    Checksum,
    FrozenContract,
    LogicalKey,
    PayloadReference,
    PositiveInteger,
    non_nil_uuid,
)
from gridcrew_contracts.evaluation_requests import (
    EvaluationRequestManifestVersion,
    request_manifest_cases,
)


class EvaluationFixtureBinding(FrozenContract):
    fixture_key: LogicalKey
    source_version: PositiveInteger
    source_registration_id: UUID

    @model_validator(mode="after")
    def identity(self) -> Self:
        non_nil_uuid(self.source_registration_id, "source_registration_id")
        return self


class CreateEvaluationDataset(FrozenContract):
    workspace_id: UUID
    business_key: LogicalKey
    name: Annotated[str, Field(min_length=1, max_length=256)]
    fixtures: tuple[EvaluationFixtureBinding, ...] = Field(min_length=20, max_length=20)
    request_manifest: EvaluationRequestManifestVersion | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def identity(self) -> Self:
        non_nil_uuid(self.workspace_id, "workspace_id")
        if not self.name.strip() or self.name != self.name.strip():
            raise ValueError("dataset name must be trimmed")
        if len({(v.fixture_key, v.source_version) for v in self.fixtures}) != 20:
            raise ValueError("dataset requires 20 distinct fixed fixture versions")
        return self


class AppendEvaluationDataset(FrozenContract):
    fixtures: tuple[EvaluationFixtureBinding, ...] = Field(min_length=20, max_length=20)
    expected_version: PositiveInteger
    request_manifest: EvaluationRequestManifestVersion | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class VerifiedEvaluationFixture(EvaluationFixtureBinding):
    artifact: PayloadReference
    evidence_id: UUID
    source_read_id: UUID
    checksum: Checksum
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=65536)]
    media_type: Literal["text/plain", "application/json"]
    data_time: AwareDatetime


class EvaluationDatasetSnapshot(FrozenContract):
    schema_version: Literal[1, 2] = 1
    dataset_id: UUID
    tenant_id: UUID
    organization_id: UUID
    workspace_id: UUID
    version: PositiveInteger
    preset_key: Literal["gridcrew.m3.synthetic.preparation.v1"] = (
        "gridcrew.m3.synthetic.preparation.v1"
    )
    preset_checksum: Checksum
    case_count: Literal[60] = 60
    # Registered references do not assert that governed execution or any evaluation succeeded.
    qualification: Literal["registered_sources_runtime_validation_pending"] = (
        "registered_sources_runtime_validation_pending"
    )
    fixtures: tuple[VerifiedEvaluationFixture, ...] = Field(min_length=20, max_length=20)
    request_manifest: EvaluationRequestManifestVersion | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def versioned_requests(self) -> Self:
        manifest = self.request_manifest
        if self.schema_version == 1:
            if manifest is not None:
                raise ValueError("Legacy datasets cannot reinterpret their case inputs")
            return self
        if manifest is None or manifest.preset_checksum != self.preset_checksum:
            raise ValueError("Dataset v2 requires its exact source-bound request manifest")
        sources = {(f.fixture_key, f.source_version, f.checksum) for f in self.fixtures}
        if any(
            (r.source.fixture_key, r.source.version, r.source.checksum) not in sources
            for case in request_manifest_cases(manifest)
            for r in case.requests
        ):
            raise ValueError("Requested source is outside the exact dataset fixture versions")
        return self


class EvaluationDatasetView(FrozenContract):
    id: UUID
    tenant_id: UUID
    organization_id: UUID
    workspace_id: UUID
    owner_principal_id: UUID
    business_key: str
    name: str
    current_version: PositiveInteger
    status: Literal["active", "disabled"]


class EvaluationDatasetVersionView(FrozenContract):
    dataset: EvaluationDatasetView
    snapshot: EvaluationDatasetSnapshot
    checksum: Checksum
    created_by: UUID
    created_at: AwareDatetime


class EvaluationDatasetList(FrozenContract):
    items: tuple[EvaluationDatasetView, ...]
    has_more: bool


class EvaluationFixtureRequirement(FrozenContract):
    fixture_key: str
    source_version: int
    display_name: str
    checksum: Checksum
    size_bytes: int
    media_type: str


class EvaluationDatasetPreset(FrozenContract):
    key: str
    checksum: Checksum
    case_count: Literal[60] = 60
    fixtures: tuple[EvaluationFixtureRequirement, ...]
