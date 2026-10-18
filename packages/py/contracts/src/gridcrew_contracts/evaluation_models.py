"""Private historical model facts; no original text, score, fee settlement or live permit."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.gateways import GatewayError, GatewayOutcome, ModelCallInputs, TokenUsage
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
    count_verification: Literal["recorded_not_recounted"] = "recorded_not_recounted"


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


class HistoricalModelAttempt(FrozenContract):
    number: Annotated[int, Field(strict=True, ge=1, le=6)]
    fence: Annotated[int, Field(strict=True, ge=1)]
    state: Literal["claimed", "abandoned_unsent", "sending", "unknown", "received"]
    target_key: LogicalKey
    sent_at: AwareDatetime | None
    send_checksum: Checksum | None
    input: HistoricalModelInput | None
    observations: tuple[HistoricalModelObservation, ...] = Field(max_length=64)
    observation_status: Literal[
        "unsent", "unobserved", "transport_unknown", "response", "conflicting"
    ]
    # Report a send once, never sum repeated Evidence or infer a missing field as zero.
    usage: TokenUsage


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
    assessment: Literal["not_scored"] = "not_scored"
