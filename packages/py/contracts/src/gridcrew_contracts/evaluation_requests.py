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


class EvaluationCaseRequestV2(EvaluationCaseRequest):
    # Authored business text, not a role label or an expected routing decision.
    business_goal: Annotated[str, Field(min_length=1, max_length=500)]
    # This is source provenance, never proof that a Tool was invoked or failed.
    dependency_state_source: Literal["user_report"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def trimmed_business_goal(self) -> Self:
        if self.business_goal != self.business_goal.strip():
            raise ValueError("Business request text must be trimmed")
        return self


class EvaluationIndexedCaseRequestV2(FrozenContract):
    case_id: CaseId
    request_indices: tuple[Annotated[int, Field(strict=True, ge=0, le=59)], ...] = Field(
        default=(), max_length=31
    )
    business_goal: Annotated[str, Field(min_length=1, max_length=500)]
    dependency_state_source: Literal["user_report"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


def _validate_indexed_manifest(
    preset_checksum: str,
    sources: tuple[EvaluationSourceRequest, ...],
    indexed: tuple[EvaluationIndexedCaseRequestV2, ...],
    expanded: tuple[EvaluationCaseRequest, ...],
) -> None:
    EvaluationRequestManifest(preset_checksum=preset_checksum, cases=expanded)
    used = {i for case in indexed for i in case.request_indices}
    if (
        not 1 <= len(sources) <= 60
        or used != set(range(len(sources)))
        or len(set(sources)) != len(sources)
    ):
        raise ValueError("Business request pool must contain unique used source requests")


class EvaluationRequestManifestV2(FrozenContract):
    profile: Literal["gridcrew.m3.synthetic.requests.v2"] = "gridcrew.m3.synthetic.requests.v2"
    preset_checksum: Checksum
    source_requests: tuple[EvaluationSourceRequest, ...] = Field(min_length=1, max_length=60)
    cases: tuple[EvaluationIndexedCaseRequestV2, ...] = Field(min_length=60, max_length=60)

    def expanded_cases(self) -> tuple[EvaluationCaseRequestV2, ...]:
        if any(i >= len(self.source_requests) for c in self.cases for i in c.request_indices):
            raise ValueError("Business request source index is outside the exact manifest pool")
        return tuple(
            EvaluationCaseRequestV2(
                case_id=c.case_id,
                business_goal=c.business_goal,
                dependency_state_source=c.dependency_state_source,
                requests=tuple(self.source_requests[i] for i in c.request_indices),
            )
            for c in self.cases
        )

    @model_validator(mode="after")
    def complete_input_cases(self) -> Self:
        _validate_indexed_manifest(
            self.preset_checksum, self.source_requests, self.cases, self.expanded_cases()
        )
        return self


class EvaluationCaseRequestV3(EvaluationCaseRequestV2):
    prior_fault_required: bool = Field(default=False, exclude_if=lambda value: not value)


class EvaluationIndexedCaseRequestV3(EvaluationIndexedCaseRequestV2):
    prior_fault_required: bool = Field(default=False, exclude_if=lambda value: not value)


class EvaluationRequestManifestV3(FrozenContract):
    profile: Literal["gridcrew.m3.synthetic.requests.v3"] = "gridcrew.m3.synthetic.requests.v3"
    preset_checksum: Checksum
    source_requests: tuple[EvaluationSourceRequest, ...] = Field(min_length=1, max_length=60)
    cases: tuple[EvaluationIndexedCaseRequestV3, ...] = Field(min_length=60, max_length=60)

    def expanded_cases(self) -> tuple[EvaluationCaseRequestV3, ...]:
        # Validate each shared source once, including instances from model_copy.
        # Multiple cases can then reference the same immutable typed source.
        sources = tuple(
            EvaluationSourceRequest.model_validate(source.model_dump())
            for source in self.source_requests
        )
        if any(
            type(i) is not int or not 0 <= i < len(sources)
            for case in self.cases
            for i in case.request_indices
        ):
            raise ValueError("Business request source index is outside the exact manifest pool")
        expanded = tuple(
            EvaluationCaseRequestV3(
                case_id=case.case_id,
                business_goal=case.business_goal,
                dependency_state_source=case.dependency_state_source,
                requests=tuple(sources[i] for i in case.request_indices),
                prior_fault_required=case.prior_fault_required,
            )
            for case in self.cases
        )
        _validate_indexed_manifest(self.preset_checksum, sources, self.cases, expanded)
        return expanded

    @model_validator(mode="after")
    def complete_input_cases(self) -> Self:
        self.expanded_cases()
        return self


type EvaluationRequestManifestVersion = (
    EvaluationRequestManifest | EvaluationRequestManifestV2 | EvaluationRequestManifestV3
)


def validate_request_manifest(value: object) -> EvaluationRequestManifestVersion:
    """Dispatch on the immutable record itself, never a current default version."""
    if isinstance(value, dict) and value.get("profile") == "gridcrew.m3.synthetic.requests.v3":
        return EvaluationRequestManifestV3.model_validate(value)
    if isinstance(value, dict) and value.get("profile") == "gridcrew.m3.synthetic.requests.v2":
        return EvaluationRequestManifestV2.model_validate(value)
    return EvaluationRequestManifest.model_validate(value)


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


def request_manifest_cases(
    manifest: EvaluationRequestManifestVersion,
) -> tuple[EvaluationCaseRequest, ...]:
    return (
        manifest.expanded_cases()
        if isinstance(manifest, (EvaluationRequestManifestV2, EvaluationRequestManifestV3))
        else manifest.cases
    )
