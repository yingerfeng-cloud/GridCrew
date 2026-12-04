"""Private native-history facts for evaluation; these are neither scores nor execution permits."""

import re
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey, non_nil_uuid
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.evaluation_approval_authorizations import (
    HistoricalApprovalAuthorizationSources,
)
from gridcrew_contracts.evaluation_history_boundary import (
    NativeHistoryBoundaryObservation,
    NativeHistoryDescendantSources,
)
from gridcrew_contracts.evaluation_timings import NativeRunTiming
from gridcrew_contracts.execution import (
    CompensateTaskResult,
    InspectTaskArtifactResult,
    MarkTaskCompensationPendingInput,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskWorkflowInput,
    TaskWorkflowResult,
)
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import NativeReference
from gridcrew_contracts.task_agent import (
    TaskAgentBootstrap,
    TaskAgentDecisionRequest,
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalPreviewReference
from gridcrew_contracts.task_agent_checkpoint import TaskAgentCheckpointRequest
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from gridcrew_contracts.task_agent_resume import TaskAgentResumeRequest
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewRequest


class EvaluationNativeUnavailable(ValueError):
    """A bounded source failure, without raw SDK errors or History payloads."""

    def __init__(self, reason: str = "evaluation.native.source_unavailable") -> None:
        if re.fullmatch(r"evaluation\.native\.[a-z0-9_]{1,96}", reason) is None:
            raise ValueError("bounded evaluation source reason required")
        super().__init__(reason)


class EvaluationNativeTarget(FrozenContract):
    tenant_id: UUID
    task_id: UUID
    organization_id: UUID
    workspace_id: UUID
    execution_principal_id: UUID
    namespace: NativeReference
    workflow_id: NativeReference
    run_id: NativeReference
    run_generation: Annotated[int, Field(strict=True, ge=1, le=32)]
    parent_run_id: NativeReference | None = None
    workflow_build_id: NativeReference
    input_digest: Checksum
    input_revision: Annotated[int, Field(strict=True, ge=1, le=7)] = 1
    release_checksum: Checksum

    @model_validator(mode="after")
    def concrete_target(self) -> "EvaluationNativeTarget":
        non_nil_uuid(self.tenant_id, "tenant_id")
        non_nil_uuid(self.task_id, "task_id")
        non_nil_uuid(self.organization_id, "organization_id")
        non_nil_uuid(self.workspace_id, "workspace_id")
        non_nil_uuid(self.execution_principal_id, "execution_principal_id")
        if (self.run_generation == 1) != (self.parent_run_id is None):
            raise ValueError("native evaluation Run must name its exact continuation parent")
        return self


class NativeDeliveryReference(FrozenContract):
    source_checksum: Checksum
    output_artifact_id: UUID
    output_artifact_version: Annotated[int, Field(strict=True, ge=1)]
    output_checksum: Checksum
    evidence_id: UUID
    byte_count: Annotated[int, Field(strict=True, ge=1, le=10485760)]

    @model_validator(mode="after")
    def concrete_delivery(self) -> "NativeDeliveryReference":
        non_nil_uuid(self.output_artifact_id, "output_artifact_id")
        non_nil_uuid(self.evidence_id, "evidence_id")
        return self


class NativePreparationFact(FrozenContract):
    kind: Literal["preparation"] = "preparation"
    result: PrepareTaskActivityResult | None
    request: TaskWorkflowInput | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )

    @model_validator(mode="after")
    def same_preparation_owner(self) -> "NativePreparationFact":
        if (
            self.request is not None
            and self.result is not None
            and (self.request.task_id != self.result.task_id)
        ):
            raise ValueError("Original preparation input and result belong to different Tasks")
        return self


class NativeCognitionFact(FrozenContract):
    kind: Literal["cognition"] = "cognition"
    inputs: ModelCallInputs
    result: CognitiveStepResult | None
    # Preserve the complete original wire contract, including funded identity.
    # Old projected sources omit this and remain explicitly unverified.
    request: ModelCallInputs | ModelCallRequest | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )

    @model_validator(mode="after")
    def original_semantics(self) -> Self:
        if self.request is not None and self.inputs != ModelCallInputs.model_validate(
            self.request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
        ):
            raise ValueError("Native cognition input projection differs from its full request")
        return self


class NativeResumeFact(FrozenContract):
    kind: Literal["resume"] = "resume"
    request: TaskAgentResumeRequest
    result: TaskAgentBootstrap | None


class NativeCheckpointFact(FrozenContract):
    kind: Literal["checkpoint"] = "checkpoint"
    request: TaskAgentCheckpointRequest
    result: TaskAgentContinuation | None


class NativeRestoreFact(FrozenContract):
    kind: Literal["restore"] = "restore"
    request: TaskWorkflowInput
    result: PrepareTaskActivityResult | None


class NativePlanFact(FrozenContract):
    kind: Literal["plan"] = "plan"
    request: TaskAgentDecisionRequest
    result: TaskAgentPlan | None


class NativeStepFact(FrozenContract):
    kind: Literal["step"] = "step"
    request: TaskAgentStepRequest
    result: TaskAgentReceipt | None


class NativePublicationPreviewFact(FrozenContract):
    kind: Literal["publication_preview"] = "publication_preview"
    request: TaskPublicationPreviewRequest
    result: TaskAgentApprovalPreviewReference | None


class NativeDeliveryFact(FrozenContract):
    kind: Literal["delivery"] = "delivery"
    request: TaskAgentDeliveryRequest
    result: NativeDeliveryReference | None
    # Private source material for independent comparison, not a safe display projection.
    original_result: InspectTaskArtifactResult | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )

    @model_validator(mode="after")
    def original_delivery_binding(self) -> "NativeDeliveryFact":
        original = self.original_result
        if original is not None and (
            original.task_id != self.request.decision.task_id
            or NativeDeliveryReference.model_validate(
                original.model_dump(include=set(NativeDeliveryReference.model_fields))
            )
            != self.result
        ):
            raise ValueError("Original delivery result must match its native request and reference")
        return self


class NativeRecordResultFact(FrozenContract):
    kind: Literal["record_result"] = "record_result"
    request: RecordTaskResultInput = Field(repr=False)
    result: PrepareTaskActivityResult | None

    @model_validator(mode="after")
    def original_record_binding(self) -> "NativeRecordResultFact":
        task_id = self.request.request.task_id
        if self.request.result.task_id != task_id or (
            self.result is not None and self.result.task_id != task_id
        ):
            raise ValueError("Recorded delivery input and preparation must belong to the same Task")
        return self


class NativeRunRegistrationFact(FrozenContract):
    kind: Literal["run_registration"] = "run_registration"
    request: TaskWorkflowInput = Field(repr=False)
    # None means the Activity did not complete. False retains a known unexpected
    # return without copying that private value into a display or error message.
    result_is_none: Annotated[bool, Field(strict=True)] | None


class NativeCompensationFact(FrozenContract):
    kind: Literal["compensation"] = "compensation"
    request: TaskWorkflowInput = Field(repr=False)
    result: CompensateTaskResult | None = Field(repr=False)


class NativeCompensationPendingFact(FrozenContract):
    kind: Literal["compensation_pending"] = "compensation_pending"
    request: MarkTaskCompensationPendingInput = Field(repr=False)
    result_is_none: Annotated[bool, Field(strict=True)] | None


type NativeActivityFact = Annotated[
    NativePreparationFact
    | NativeCognitionFact
    | NativeResumeFact
    | NativeCheckpointFact
    | NativeRestoreFact
    | NativePlanFact
    | NativeStepFact
    | NativePublicationPreviewFact
    | NativeDeliveryFact
    | NativeRecordResultFact
    | NativeRunRegistrationFact
    | NativeCompensationFact
    | NativeCompensationPendingFact,
    Field(discriminator="kind"),
]


type NativeActivityState = Literal["pending", "completed", "failed", "canceled", "timed_out"]
type NativeRunStatus = Literal[
    "running", "completed", "failed", "canceled", "terminated", "timed_out", "continued_as_new"
]


class EvaluationNativeActivity(FrozenContract):
    scheduled_event_id: Annotated[int, Field(strict=True, ge=1)]
    activity_id: NativeReference
    activity_type: NativeReference
    task_queue: NativeReference
    input_checksum: Checksum
    result_checksum: Checksum | None
    last_started_attempt: Annotated[int, Field(strict=True, ge=1)] | None
    terminal_started_event_id: Annotated[int, Field(strict=True, ge=-1)] | None
    state: NativeActivityState
    failure_code: LogicalKey | None
    fact: NativeActivityFact | None

    @model_validator(mode="after")
    def terminal_payload(self) -> "EvaluationNativeActivity":
        if (self.state == "completed") != (self.result_checksum is not None):
            raise ValueError("only native completed Activities describe result payload checksums")
        return self


class NativeWorkerBuildObservation(FrozenContract):
    event_id: Annotated[int, Field(strict=True, ge=1)]
    build_id: NativeReference
    observed_at: AwareDatetime


class EvaluationNativeRun(FrozenContract):
    profile: Literal["gridcrew.evaluation.native-history.v1"] = (
        "gridcrew.evaluation.native-history.v1"
    )
    target: EvaluationNativeTarget
    status: NativeRunStatus
    started_at: AwareDatetime
    closed_at: AwareDatetime | None
    observed_at: AwareDatetime
    next_run_id: NativeReference | None
    first_run_id: NativeReference | None
    started_input_checksum: Checksum
    continued_input_checksum: Checksum | None
    started_agent_continuation: TaskAgentContinuation | None = None
    continued_agent_continuation: TaskAgentContinuation | None = None
    memo_checksum: Checksum
    event_count: Annotated[int, Field(strict=True, ge=1, le=4096)]
    history_bytes: Annotated[int, Field(strict=True, ge=1, le=8388608)]
    history_checksum: Checksum
    history_boundary: NativeHistoryBoundaryObservation | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    descendant_histories: NativeHistoryDescendantSources | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    timing: "NativeRunTiming | None" = Field(default=None, exclude_if=lambda v: v is None)
    worker_build_ids: tuple[NativeReference, ...] = Field(max_length=64)
    worker_build_observations: tuple[NativeWorkerBuildObservation, ...] = Field(
        default=(), max_length=4096
    )
    cancel_requested: bool
    activities: tuple[EvaluationNativeActivity, ...] = Field(max_length=256)
    result: NativeDeliveryReference | None
    # Retain the decoded original, including arbitrary summary fields, as private evidence.
    original_result: TaskWorkflowResult | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )
    original_start_input: TaskWorkflowInput | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )
    original_continued_input: TaskWorkflowInput | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )
    failure_code: LogicalKey | None
    assessment: Literal["not_scored"] = "not_scored"

    @model_validator(mode="after")
    def native_shape(self) -> "EvaluationNativeRun":
        for request, generation, parent in (
            (self.original_start_input, self.target.run_generation, self.target.parent_run_id),
            (self.original_continued_input, self.target.run_generation + 1, self.target.run_id),
        ):
            if request is not None and (
                request.tenant_id,
                request.task_id,
                request.run_generation,
                request.parent_run_id,
            ) != (self.target.tenant_id, self.target.task_id, generation, parent):
                raise ValueError("Original Workflow input belongs to another native execution")
        if self.original_continued_input is not None and self.status != "continued_as_new":
            raise ValueError("Only a native continuation carries a continued input")
        if (
            self.original_start_input is not None
            and self.original_start_input.agent_continuation != self.started_agent_continuation
        ) or (
            self.original_continued_input is not None
            and self.original_continued_input.agent_continuation
            != self.continued_agent_continuation
        ):
            raise ValueError(
                "Original Workflow input differs from its native continuation projection"
            )
        original = self.original_result
        if original is not None and (
            (original.tenant_id, original.task_id, original.workflow_id, original.run_id)
            != (
                self.target.tenant_id,
                self.target.task_id,
                self.target.workflow_id,
                self.target.run_id,
            )
            or NativeDeliveryReference.model_validate(
                original.model_dump(include=set(NativeDeliveryReference.model_fields))
            )
            != self.result
        ):
            raise ValueError("Original Workflow result must match its native Run and reference")
        boundary = self.history_boundary
        if boundary is not None and (
            boundary.event_count != self.event_count
            or (
                boundary.history_checksum is not None
                and boundary.history_checksum != self.history_checksum
            )
            or (boundary.history_bytes is not None and boundary.history_bytes != self.history_bytes)
        ):
            raise ValueError("Raw History observation must bind the same complete original Run")
        if (
            self.descendant_histories is not None
            and self.descendant_histories.parent_history_checksum != self.history_checksum
        ):
            raise ValueError("Descendant observations must bind this original parent History")
        ids = tuple(a.scheduled_event_id for a in self.activities)
        if (
            (self.status == "running") != (self.closed_at is None)
            or (self.status == "completed") != (self.result is not None)
            or (self.status == "continued_as_new") != (self.next_run_id is not None)
            or (self.status == "continued_as_new") != (self.continued_input_checksum is not None)
            or (self.closed_at is not None and self.closed_at < self.started_at)
            or ids != tuple(sorted(set(ids)))
            or any(i > self.event_count for i in ids)
            or self.worker_build_ids != tuple(sorted(set(self.worker_build_ids)))
            or self.worker_build_ids
            != tuple(sorted({b.build_id for b in self.worker_build_observations}))
            or any(b.event_id > self.event_count for b in self.worker_build_observations)
            or (
                self.started_agent_continuation is not None
                and (
                    self.started_agent_continuation.run_generation,
                    self.started_agent_continuation.parent_run_id,
                    self.started_agent_continuation.input_digest,
                    self.started_agent_continuation.input_revision,
                )
                != (
                    self.target.run_generation,
                    self.target.parent_run_id,
                    self.target.input_digest,
                    self.target.input_revision,
                )
            )
            or (
                self.continued_agent_continuation is not None
                and (
                    self.status != "continued_as_new"
                    or (
                        self.continued_agent_continuation.run_generation,
                        self.continued_agent_continuation.parent_run_id,
                    )
                    != (self.target.run_generation + 1, self.target.run_id)
                )
            )
        ):
            raise ValueError("native source status, result or event references are inconsistent")
        if self.timing is not None:
            from datetime import UTC, datetime, timedelta

            t = self.timing
            epoch = datetime(1970, 1, 1, tzinfo=UTC)
            if (
                t.history_checksum != self.history_checksum
                or (t.close is None) != (self.closed_at is None)
                or t.start.timestamp_ns // 1000
                != (self.started_at - epoch) // timedelta(microseconds=1)
                or (
                    t.close is not None
                    and (
                        t.close.event_id != self.event_count
                        or self.closed_at is None
                        or t.close.timestamp_ns // 1000
                        != (self.closed_at - epoch) // timedelta(microseconds=1)
                    )
                )
                or tuple(v.scheduled.event_id for v in t.activities) != ids
                or any(
                    (a.state == "pending") != (b.terminal is None)
                    for a, b in zip(self.activities, t.activities, strict=True)
                )
                or any(i > self.event_count for i in t.unresolved_wait_events)
            ):
                raise ValueError("Native timing must describe the same full original Run")
        return self


class EvaluationCaseNativeSources(FrozenContract):
    profile: Literal["gridcrew.evaluation.case-native-sources.v1"] = (
        "gridcrew.evaluation.case-native-sources.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    runs: tuple[EvaluationNativeRun, ...] = Field(min_length=1, max_length=32)
    approval_authorizations: HistoricalApprovalAuthorizationSources | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    assessment: Literal["not_scored"] = "not_scored"
