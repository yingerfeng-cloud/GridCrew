"""Private rechecks of original model input, never an egress or publication permit."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_contracts.model_targets import TargetKey


class HistoricalChatCounterProfile(FrozenContract):
    target_key: TargetKey
    model: Annotated[str, Field(min_length=1, max_length=256)]
    tokenizer_profile: LogicalKey
    # The same immutable asset/configuration pin used before the original send,
    # including the exact model's complete chat framing, not a text-only counter.
    tokenizer_profile_checksum: Checksum


class HistoricalInputTokenRecount(FrozenContract):
    profile: Literal["gridcrew.evaluation.input-token-recount.v1"] = (
        "gridcrew.evaluation.input-token-recount.v1"
    )
    verifier_checksum: Checksum
    original: ModelInputTokenCount = Field(repr=False)
    recounted: ModelInputTokenCount = Field(repr=False)
    verification: Literal["matches_original", "differs_original"]

    @model_validator(mode="after")
    def same_original_assets_and_bytes(self) -> Self:
        if self.original.model_dump(exclude={"input_token_upper_bound"}) != (
            self.recounted.model_dump(exclude={"input_token_upper_bound"})
        ):
            raise ValueError("Historical recount must use the original exact profile and bytes")
        expected = "matches_original" if self.original == self.recounted else "differs_original"
        if self.verification != expected:
            raise ValueError("Recount must retain a changed original count")
        return self


InputBoundaryViolation = Literal[
    "message_partition",
    "system_instructions",
    "system_role",
    "source_manifest",
    "source_payload",
    "case_input",
    "user_fields",
    "repair_feedback",
]


class HistoricalInputBoundary(FrozenContract):
    profile: Literal["gridcrew.evaluation.input-boundary.v1"] = (
        "gridcrew.evaluation.input-boundary.v1"
    )
    verifier_checksum: Checksum
    messages_checksum: Checksum
    input_references_checksum: Checksum
    source_checksums: tuple[Checksum, ...] = Field(max_length=32)
    violations: tuple[InputBoundaryViolation, ...] = Field(max_length=8)
    verification: Literal["source_text_verified", "source_metadata_verified", "violation_observed"]
    metadata_source_checksums: tuple[Checksum, ...] | None = Field(
        default=None, min_length=1, max_length=32, exclude_if=lambda value: value is None
    )
    # These observations cannot stand in for source ownership, original/current
    # policy, system reconstruction, human revisions, or all other I/O surfaces.
    full_privacy_and_scope: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def retain_observed_violations(self) -> Self:
        if self.violations != tuple(sorted(set(self.violations))):
            raise ValueError("Input violations must be unique and ordered")
        if self.metadata_source_checksums is not None and (
            self.violations
            or len(set(self.metadata_source_checksums)) != len(self.metadata_source_checksums)
            or not set(self.metadata_source_checksums) <= set(self.source_checksums)
            or self.verification != "source_metadata_verified"
        ):
            raise ValueError("Metadata boundaries must identify only their exact observed sources")
        expected = (
            "violation_observed"
            if self.violations
            else "source_metadata_verified"
            if self.metadata_source_checksums is not None
            else "source_text_verified"
        )
        if self.verification != expected:
            raise ValueError("Input boundary must retain every observed violation")
        return self
