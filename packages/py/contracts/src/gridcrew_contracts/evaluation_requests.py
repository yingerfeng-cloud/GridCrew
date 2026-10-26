"""Versioned requested locations, separate from evaluation answers and authorization."""

from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from gridcrew_contracts.assembly import (
    Checksum,
    FrozenContract,
    PayloadReference,
    PositiveInteger,
    non_nil_uuid,
)
from gridcrew_contracts.document_facts import FactLocator
from gridcrew_contracts.evaluation import CaseId, SyntheticFixtureReference

REQUEST_MANIFEST_PROFILE: Final = "gridcrew.m3.synthetic.requests.v1"
CASE_INPUT_PROFILE_V2: Final = "gridcrew.m3.synthetic.case-input.v2"


class EvaluationSourceRequest(FrozenContract):
    source: SyntheticFixtureReference
    locators: tuple[FactLocator, ...] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def unique_bounded_locations(self) -> Self:
        if len(set(self.locators)) != len(self.locators) or any(
            len(path.split(".")) > 16 for path in self.locators
        ):
            raise ValueError("Requested locations must be unique and bounded")
        return self


class EvaluationCaseRequest(FrozenContract):
    # This joins the private Dataset record; it is never a model-wire field.
    case_id: CaseId
    requests: tuple[EvaluationSourceRequest, ...] = Field(default=(), max_length=31)

    @model_validator(mode="after")
    def distinct_sources(self) -> Self:
        identities = [(r.source.fixture_key, r.source.version) for r in self.requests]
        if len(identities) != len(set(identities)):
            raise ValueError("A request must not repeat a source version")
        return self


class EvaluationRequestManifest(FrozenContract):
    profile: Literal["gridcrew.m3.synthetic.requests.v1"] = REQUEST_MANIFEST_PROFILE
    preset_checksum: Checksum
    cases: tuple[EvaluationCaseRequest, ...] = Field(min_length=60, max_length=60)

    @model_validator(mode="after")
    def complete_input_cases(self) -> Self:
        expected = {
            f"{role}-{slice_key}{number:02}"
            for role in ("source_cite", "file_verify", "delivery_review")
            for slice_key in ("N", "S")
            for number in range(1, 11)
        }
        if {case.case_id for case in self.cases} != expected:
            raise ValueError("Request manifest requires the exact60 distinct input cases")
        return self


class EvaluationRequestBinding(FrozenContract):
    """Identity supplied after the trusted resolver verifies the actual Run chain."""

    dataset_id: UUID
    dataset_version: PositiveInteger
    dataset_checksum: Checksum
    request_manifest_checksum: Checksum
    case_id: CaseId

    @model_validator(mode="after")
    def real_dataset_identity(self) -> Self:
        non_nil_uuid(self.dataset_id, "dataset_id")
        return self


class EvaluationRequestSourceBinding(FrozenContract):
    """An actual Dataset/Run Artifact pin; equal bytes do not establish source identity."""

    source: SyntheticFixtureReference
    artifact: PayloadReference

    @model_validator(mode="after")
    def matching_byte_pin(self) -> Self:
        if self.source.checksum != self.artifact.checksum:
            raise ValueError("Requested source and actual Artifact checksums must match")
        return self


class EvaluationIndexedSourceRequest(FrozenContract):
    source_index: Annotated[int, Field(strict=True, ge=0, le=30)]


class EvaluationRequestInputV2(FrozenContract):
    profile: Literal["gridcrew.m3.synthetic.case-input.v2"] = CASE_INPUT_PROFILE_V2
    request_manifest_checksum: Checksum
    goal: Annotated[str, Field(min_length=1, max_length=2000)]
    parameters: dict[str, JsonValue]
    # These are requested locations, not a selected Skill, plan or fact values.
    request_encoding: Literal["zero-based-user-sources.requested_locators.v1"] = (
        "zero-based-user-sources.requested_locators.v1"
    )
    requests: tuple[EvaluationIndexedSourceRequest, ...] = Field(max_length=31)

    @model_validator(mode="after")
    def no_evaluation_answers_or_labels(self) -> Self:
        forbidden = {
            "case_id",
            "position_key",
            "scenario",
            "slice",
            "operation_variant",
            "runtime_fixture_status",
            "preparation_file_byte_limit",
            "runtime_file_limit_status",
            "expected_facts",
            "expected_disposition",
            "expected_skill_key",
            "expected_references",
            "expected_missing_inputs",
            "value_json",
            "hard_gate",
            "threshold",
            "thresholds",
        }
        if forbidden.intersection(self.parameters):
            raise ValueError("Model request parameters contain evaluation labels or answers")
        identities = [r.source_index for r in self.requests]
        if len(identities) != len(set(identities)):
            raise ValueError("Model request must not repeat a document version")
        return self
