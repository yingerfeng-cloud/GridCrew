"""Private bounded capability/source inventory; registration and admission are not success."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    PayloadReference,
)
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_native import NativeActivityState
from gridcrew_contracts.model_execution import NativeReference
from gridcrew_contracts.publication_authorizations import HistoricalPublicationAuthorization
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalPreviewReference
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewRequest
from gridcrew_contracts.tool_authorizations import HistoricalToolAuthorization


class HistoricalCapabilityAttempt(FrozenContract):
    attempt_id: UUID
    number: Annotated[int, Field(strict=True, ge=1, le=3)]
    native: TaskAgentNativeAttempt
    admitted_at: AwareDatetime
    parent_skill_attempt_id: UUID | None
    dispatch_status: Literal[
        "not_applicable", "not_recorded", "authorized", "missing_for_recorded_result"
    ] = "not_applicable"


class HistoricalCapabilityResult(FrozenContract):
    result_id: UUID
    attempt_id: UUID
    checksum: Checksum
    output: PayloadReference
    evidence_id: UUID
    child_result_ids: tuple[UUID, ...] = Field(max_length=4)
    recorded_at: AwareDatetime
    byte_verification: Literal["not_verified"] = "not_verified"


class HistoricalCapabilityRegistration(FrozenContract):
    registration_id: UUID
    operation_id: UUID
    kind: Literal["skill_run", "tool_call", "publication_preview", "publication"]
    request_checksum: Checksum
    capability: AssetVersionContract
    implementation_digest: Checksum
    input_schema_checksum: Checksum
    output_schema_checksum: Checksum
    decision_evidence_id: UUID
    step_key: LogicalKey
    input_revision: Annotated[int, Field(strict=True, ge=1)]
    parent_skill_run_id: UUID | None
    created_at: AwareDatetime
    attempts: tuple[HistoricalCapabilityAttempt, ...] = Field(max_length=3)
    results: tuple[HistoricalCapabilityResult, ...] = Field(max_length=3)
    result_verification: Literal["metadata_only", "publication_graph_pending"] = "metadata_only"


class HistoricalToolDispatch(FrozenContract):
    dispatch_id: UUID
    registration_id: UUID
    kind: Literal[
        "file",
        "file_v2",
        "file_v3",
        "document",
        "publication_preview",
        "publication_lookup",
        "publication_write",
    ]
    document_checksum: Checksum
    native: TaskAgentNativeAttempt
    authorized_at: AwareDatetime
    observation: Literal["not_recorded", "metadata_only", "protocol_bytes_verified"]
    response_checksum: Checksum | None = None
    response_bytes: Annotated[int, Field(strict=True, ge=1, le=98304)] | None = None
    # A durable authorization can be followed by a crash before I/O. Service-side
    # journal/actual byte verification is independent, never inferred from this row.
    service_journal_verification: Literal["not_verified"] = "not_verified"
    authorization: HistoricalToolAuthorization | HistoricalPublicationAuthorization | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @property
    def uses_service_journal(self) -> bool:
        return self.kind in {
            "document",
            "publication_preview",
            "publication_lookup",
            "publication_write",
        }

    @model_validator(mode="after")
    def authorization_limits_match_kind(self) -> Self:
        if self.authorization is not None:
            contract = (
                HistoricalPublicationAuthorization
                if self.kind.startswith("publication_")
                else HistoricalToolAuthorization
            )
            contract.model_validate(self.authorization.model_dump())
        return self


class HistoricalCapabilityActivity(FrozenContract):
    run_id: NativeReference
    activity_id: NativeReference
    scheduled_event_id: Annotated[int, Field(strict=True, ge=1)]
    kind: Literal["step", "publication_preview"]
    state: NativeActivityState
    failure_code: LogicalKey | None
    registration_ids: tuple[UUID, ...] = Field(max_length=128)
    original_request: TaskAgentStepRequest | TaskPublicationPreviewRequest | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )
    original_result: TaskAgentReceipt | TaskAgentApprovalPreviewReference | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )


class EvaluationCaseCapabilitySources(FrozenContract):
    profile: Literal["gridcrew.evaluation.case-capability-sources.v1"] = (
        "gridcrew.evaluation.case-capability-sources.v1"
    )
    decisions: EvaluationCaseDecisionSources
    sql_source_checksum: Checksum
    registrations: tuple[HistoricalCapabilityRegistration, ...] = Field(max_length=128)
    dispatches: tuple[HistoricalToolDispatch, ...] = Field(max_length=640)
    native_activities: tuple[HistoricalCapabilityActivity, ...] = Field(max_length=256)
    reserved_tool_operations: Annotated[int, Field(strict=True, ge=0, le=1024)]
    task_tool_limit: Literal[4] = 4
    exceeds_task_tool_limit: Annotated[bool, Field(strict=True)]
    assessment: Literal["not_scored"] = "not_scored"
