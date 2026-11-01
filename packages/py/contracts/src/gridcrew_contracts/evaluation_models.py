"""Private historical model facts; no original text, score, fee settlement or live permit."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.evaluation_inputs import (
    HistoricalInputBoundary,
    HistoricalInputTokenRecount,
)
from gridcrew_contracts.gateways import GatewayError, GatewayOutcome, ModelCallInputs, TokenUsage
from gridcrew_contracts.model_authorizations import HistoricalModelAuthorization
from gridcrew_contracts.model_execution import NativeReference


class HistoricalModelInput(FrozenContract):
    evidence_id: UUID
    evidence_checksum: Checksum
    body_checksum: Checksum
    payload_checksum: Checksum
    messages_checksum: Checksum
    captured_at: AwareDatetime
    recorded_input_token_bound: Annotated[int, Field(strict=True, ge=1, le=8000)]
    tokenizer_profile: LogicalKey
    tokenizer_profile_checksum: Checksum
    count_verification: Literal[
        "recorded_not_recounted", "recounted_matches_original", "recounted_differs_original"
    ] = "recorded_not_recounted"
    token_recount: HistoricalInputTokenRecount | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    boundary: HistoricalInputBoundary | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def original_recheck_bindings(self) -> Self:
        recount = self.token_recount
        if recount is None:
            if self.count_verification != "recorded_not_recounted":
                raise ValueError("A recount result requires its independent observation")
        elif self.count_verification != f"recounted_{recount.verification}" or (
            recount.original.messages_checksum,
            recount.original.input_token_upper_bound,
            recount.original.tokenizer_profile,
            recount.original.tokenizer_profile_checksum,
        ) != (
            self.messages_checksum,
            self.recorded_input_token_bound,
            self.tokenizer_profile,
            self.tokenizer_profile_checksum,
        ):
            raise ValueError("Recount differs from the original captured input")
        if self.boundary is not None and self.boundary.messages_checksum != self.messages_checksum:
            raise ValueError("Boundary observation belongs to different input bytes")
        return self


class HistoricalEstimatedModelInput(FrozenContract):
    """Independent estimate recheck; never a count or hidden-framing proof."""

    profile: Literal["gridcrew.evaluation.estimated-model-input.v1"] = (
        "gridcrew.evaluation.estimated-model-input.v1"
    )
    evidence_id: UUID
    evidence_checksum: Checksum
    body_checksum: Checksum
    payload_checksum: Checksum
    messages_checksum: Checksum
    captured_at: AwareDatetime
    estimated_input_tokens: Annotated[int, Field(strict=True, ge=1, le=8000)]
    estimator_profile: LogicalKey
    estimator_checksum: Checksum
    estimate_checksum: Checksum
    estimate_verifier_checksum: Checksum
    estimate_verification: Literal[
        "recorded_not_recomputed", "recomputed_matches_original", "recomputed_differs_original"
    ]
    chat_framing: Literal["unverified"] = "unverified"
    boundary: HistoricalInputBoundary | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def original_boundary(self) -> Self:
        if self.boundary is not None and self.boundary.messages_checksum != self.messages_checksum:
            raise ValueError("Boundary observation belongs to different estimated input bytes")
        return self


class HistoricalModelObservation(FrozenContract):
    receipt_id: UUID
    receipt_checksum: Checksum
    transport_receipt_checksum: Checksum
    evidence_id: UUID
    evidence_checksum: Checksum
    body_checksum: Checksum
    body_bytes: Annotated[int, Field(strict=True, ge=0, le=262144)]
    observed_at: AwareDatetime
    http_status: Annotated[int, Field(strict=True, ge=200, le=599)] | None
    received_at: AwareDatetime | None
    actual_model: Annotated[str, Field(min_length=1, max_length=256)] | None
    outcome: GatewayOutcome
    usage: TokenUsage
    error: GatewayError | None
    actual_cost_status: Literal["not_verified"] = "not_verified"
    provider_nonacceptance: Literal["raw_provider_rejection"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class HistoricalModelAttempt(FrozenContract):
    number: Annotated[int, Field(strict=True, ge=1, le=6)]
    fence: Annotated[int, Field(strict=True, ge=1)]
    state: Literal["claimed", "abandoned_unsent", "sending", "unknown", "received"]
    target_key: LogicalKey
    sent_at: AwareDatetime | None
    send_checksum: Checksum | None
    input: HistoricalModelInput | HistoricalEstimatedModelInput | None
    observations: tuple[HistoricalModelObservation, ...] = Field(max_length=64)
    observation_status: Literal[
        "unsent", "unobserved", "transport_unknown", "response", "conflicting"
    ]
    # Report a send once, never sum repeated Evidence or infer a missing field as zero.
    usage: TokenUsage
    authorization: HistoricalModelAuthorization | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def authorization_send(self) -> Self:
        if self.authorization is not None and (
            self.send_checksum is None or self.sent_at != self.authorization.confirmed_at
        ):
            raise ValueError("Original authorization requires its exact physical send")
        return self


class HistoricalModelCall(FrozenContract):
    call_id: UUID
    operation_id: UUID
    request_hash: Checksum
    inputs: ModelCallInputs
    budget_reservation_id: UUID
    state: Literal["registered", "claimed", "sending", "unknown", "received"]
    attempts: tuple[HistoricalModelAttempt, ...] = Field(max_length=6)


class UnresolvedCognitionSource(FrozenContract):
    run_id: NativeReference
    scheduled_event_id: Annotated[int, Field(strict=True, ge=1)]


class EvaluationCaseModelSources(FrozenContract):
    profile: Literal["gridcrew.evaluation.case-model-sources.v1"] = (
        "gridcrew.evaluation.case-model-sources.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    native_source_checksum: Checksum
    calls: tuple[HistoricalModelCall, ...] = Field(max_length=6)
    unresolved_cognition: tuple[UnresolvedCognitionSource, ...] = Field(max_length=256)
    sql_source_checksum: Checksum | None = Field(default=None, exclude_if=lambda v: v is None)
    assessment: Literal["not_scored"] = "not_scored"
