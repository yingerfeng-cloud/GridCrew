"""Deterministic M2 digital employee task workflow."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from uuid import NAMESPACE_URL, uuid5

from gridcrew_contracts import (
    ApprovalWorkflowInput,
    ApprovalWorkflowOutcome,
    CommandProcessingResult,
    CommitApprovedTaskInput,
    InputCommandMessage,
    InputRevisionOutcome,
    InspectTaskArtifactResult,
    OpenInputRequestInput,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    StageTaskArtifactResult,
    TaskWorkflowInput,
    TaskWorkflowResult,
    approval_subject_digest,
)
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_ACCEPT_INPUT_ACTIVITY_NAME,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_COMMIT_APPROVED_ACTIVITY_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_INSPECT_ARTIFACT_ACTIVITY_NAME,
    TASK_OPEN_INPUT_ACTIVITY_NAME,
    TASK_PREPARE_ACTIVITY_NAME,
    TASK_RECORD_RESULT_ACTIVITY_NAME,
    TASK_STAGE_ARTIFACT_ACTIVITY_NAME,
    TASK_TIMEOUT_INPUT_ACTIVITY_NAME,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)


@workflow.defn(name=TASK_WORKFLOW_NAME)
class DigitalEmployeeTaskWorkflow:
    """Validate trusted facts, inspect real bytes, and commit a verified deliverable."""

    def __init__(self) -> None:
        self._phase = "initializing"
        self._human_round: int | None = None
        self._input_request: OpenInputRequestInput | None = None
        self._input_outcome: InputRevisionOutcome | None = None
        self._input_lock = asyncio.Lock()

    @workflow.run
    async def run(self, request: TaskWorkflowInput) -> TaskWorkflowResult:
        prepared: PrepareTaskActivityResult = await workflow.execute_activity(
            TASK_PREPARE_ACTIVITY_NAME,
            request,
            task_queue=TASK_CONTROL_TASK_QUEUE,
            result_type=PrepareTaskActivityResult,
            schedule_to_close_timeout=timedelta(minutes=2),
            start_to_close_timeout=timedelta(seconds=20),
            heartbeat_timeout=timedelta(seconds=5),
            retry_policy=_retry_policy(),
        )
        if prepared.approval_required:
            result = await self._approved_result(request, prepared)
        else:
            result = await workflow.execute_activity(
                TASK_INSPECT_ARTIFACT_ACTIVITY_NAME,
                request,
                task_queue=TASK_ARTIFACT_TASK_QUEUE,
                result_type=InspectTaskArtifactResult,
                schedule_to_close_timeout=timedelta(minutes=5),
                start_to_close_timeout=timedelta(minutes=2),
                heartbeat_timeout=timedelta(seconds=10),
                retry_policy=_retry_policy(),
            )
        await workflow.execute_activity(
            TASK_RECORD_RESULT_ACTIVITY_NAME,
            RecordTaskResultInput(request=request, result=result),
            task_queue=TASK_CONTROL_TASK_QUEUE,
            result_type=PrepareTaskActivityResult,
            schedule_to_close_timeout=timedelta(minutes=2),
            start_to_close_timeout=timedelta(seconds=20),
            heartbeat_timeout=timedelta(seconds=5),
            retry_policy=_retry_policy(),
        )
        info = workflow.info()
        return TaskWorkflowResult(
            tenant_id=request.tenant_id,
            task_id=request.task_id,
            workflow_id=info.workflow_id,
            run_id=info.run_id,
            source_checksum=result.source_checksum,
            output_artifact_id=result.output_artifact_id,
            output_artifact_version=result.output_artifact_version,
            output_checksum=result.output_checksum,
            evidence_id=result.evidence_id,
            byte_count=result.byte_count,
            content_summary=result.content_summary,
        )

    async def _approved_result(
        self,
        request: TaskWorkflowInput,
        prepared: PrepareTaskActivityResult,
    ) -> InspectTaskArtifactResult:
        if prepared.approver_principal_id is None or prepared.requester_principal_id is None:
            raise ApplicationError(
                "Approval-gated Task has no assigned approver",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        self._phase = "staging_result"
        stage: StageTaskArtifactResult = await workflow.execute_activity(
            TASK_STAGE_ARTIFACT_ACTIVITY_NAME,
            request,
            task_queue=TASK_ARTIFACT_TASK_QUEUE,
            result_type=StageTaskArtifactResult,
            schedule_to_close_timeout=timedelta(minutes=5),
            start_to_close_timeout=timedelta(minutes=2),
            heartbeat_timeout=timedelta(seconds=10),
            retry_policy=_retry_policy(),
        )
        approval_id = uuid5(
            NAMESPACE_URL,
            f"gridcrew/m2/approval/{request.tenant_id}/{request.task_id}",
        )
        round_number = 1
        approver_id = prepared.approver_principal_id
        current_input_digest = prepared.input_digest
        input_revision_id = None
        input_round = 0
        while True:
            self._phase = "waiting_approval"
            self._human_round = round_number
            subject_digest = approval_subject_digest(
                tenant_id=request.tenant_id,
                task_id=request.task_id,
                round=round_number,
                input_digest=current_input_digest,
                input_revision_id=input_revision_id,
                source_checksum=stage.source_checksum,
                output_checksum=stage.output_checksum,
                output_size_bytes=stage.output_size_bytes,
            )
            child_request = ApprovalWorkflowInput(
                tenant_id=request.tenant_id,
                task_id=request.task_id,
                approval_id=approval_id,
                round=round_number,
                subject_digest=subject_digest,
                input_digest=current_input_digest,
                input_revision_id=input_revision_id,
                source_checksum=stage.source_checksum,
                output_checksum=stage.output_checksum,
                output_size_bytes=stage.output_size_bytes,
                target_action="task:deliver_result",
                risk_level=prepared.risk_level,
                approver_principal_id=approver_id,
                escalation_principal_id=prepared.escalation_principal_id,
                deadline_at=workflow.now() + timedelta(days=1),
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
            )
            child_id = (
                f"gc-approval-v1-{request.tenant_id.hex}-{request.task_id.hex}-r{round_number}"
            )
            outcome: ApprovalWorkflowOutcome = await workflow.execute_child_workflow(
                APPROVAL_WORKFLOW_NAME,
                child_request,
                id=child_id,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                result_type=ApprovalWorkflowOutcome,
            )
            if (
                outcome.approval_id != approval_id
                or outcome.round != round_number
                or outcome.subject_digest != subject_digest
            ):
                raise ApplicationError(
                    "Approval child returned another subject",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
            if outcome.decision in {"approved", "conditionally_approved"}:
                self._phase = "committing_approved_result"
                committed: InspectTaskArtifactResult = await workflow.execute_activity(
                    TASK_COMMIT_APPROVED_ACTIVITY_NAME,
                    CommitApprovedTaskInput(request=request, stage=stage, approval=outcome),
                    task_queue=TASK_ARTIFACT_TASK_QUEUE,
                    result_type=InspectTaskArtifactResult,
                    schedule_to_close_timeout=timedelta(minutes=5),
                    start_to_close_timeout=timedelta(minutes=2),
                    heartbeat_timeout=timedelta(seconds=10),
                    retry_policy=_retry_policy(),
                )
                return committed
            if outcome.decision == "timed_out" and round_number == 1:
                if prepared.escalation_principal_id is not None:
                    approver_id = prepared.escalation_principal_id
                    round_number += 1
                    continue
                self._phase = "blocked_no_escalation"
                await workflow.wait_condition(lambda: False)
            if outcome.decision == "changes_requested":
                self._phase = "waiting_input"
                input_round += 1
                self._input_outcome = None
                opened = OpenInputRequestInput(
                    tenant_id=request.tenant_id,
                    task_id=request.task_id,
                    round=input_round,
                    baseline_input_digest=current_input_digest,
                    assignee_principal_id=prepared.requester_principal_id,
                    deadline_at=workflow.now() + timedelta(days=1),
                    correlation_id=request.correlation_id,
                    trace_id=request.trace_id,
                )
                await workflow.execute_activity(
                    TASK_OPEN_INPUT_ACTIVITY_NAME,
                    opened,
                    task_queue=TASK_CONTROL_TASK_QUEUE,
                    result_type=OpenInputRequestInput,
                    schedule_to_close_timeout=timedelta(minutes=2),
                    start_to_close_timeout=timedelta(seconds=20),
                    retry_policy=_retry_policy(),
                )
                self._input_request = opened
                try:
                    await workflow.wait_condition(
                        lambda: self._input_outcome is not None,
                        timeout=max(opened.deadline_at - workflow.now(), timedelta(0)),
                    )
                except TimeoutError as error:
                    async with self._input_lock:
                        if self._input_outcome is None:
                            await workflow.execute_activity(
                                TASK_TIMEOUT_INPUT_ACTIVITY_NAME,
                                opened,
                                task_queue=TASK_CONTROL_TASK_QUEUE,
                                result_type=OpenInputRequestInput,
                                schedule_to_close_timeout=timedelta(minutes=2),
                                start_to_close_timeout=timedelta(seconds=20),
                                retry_policy=_retry_policy(),
                            )
                            raise ApplicationError(
                                "Input request timed out without a revision",
                                type="GridCrewInputTimedOut",
                                non_retryable=True,
                            ) from error
                revision = self._resolved_input()
                current_input_digest = revision.input_digest
                input_revision_id = revision.revision_id
                self._input_request = None
                round_number += 1
                continue
            if outcome.decision == "timed_out":
                self._phase = "blocked_escalation_expired"
                await workflow.wait_condition(lambda: False)
            raise ApplicationError(
                "Approval rejected result delivery",
                type="GridCrewApprovalRejected",
                non_retryable=True,
            )

    @workflow.query(name="state")
    def state(self) -> dict[str, object]:
        return {
            "phase": self._phase,
            "human_round": self._human_round,
            "input_round": self._input_request.round if self._input_request else None,
        }

    def _resolved_input(self) -> InputRevisionOutcome:
        if self._input_outcome is None:
            raise RuntimeError("input wait closed without a durable revision")
        return self._input_outcome

    @workflow.update(name="provide_input")
    async def provide_input(self, message: InputCommandMessage) -> CommandProcessingResult:
        async with self._input_lock:
            result: CommandProcessingResult = await workflow.execute_activity(
                TASK_ACCEPT_INPUT_ACTIVITY_NAME,
                message,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                result_type=CommandProcessingResult,
                schedule_to_close_timeout=timedelta(minutes=2),
                start_to_close_timeout=timedelta(seconds=20),
                retry_policy=_retry_policy(),
            )
            if result.phase == "completed":
                if result.input_revision is None:
                    raise RuntimeError("completed input command has no durable revision")
                self._input_outcome = result.input_revision
            return result

    @provide_input.validator
    def validate_provide_input(self, message: InputCommandMessage) -> None:
        opened = self._input_request
        if (
            opened is None
            or message.tenant_id != opened.tenant_id
            or message.task_id != opened.task_id
            or message.round != opened.round
        ):
            raise ValueError("input command targets another round")


def _retry_policy() -> RetryPolicy:
    return RetryPolicy(
        initial_interval=timedelta(seconds=1),
        backoff_coefficient=2,
        maximum_interval=timedelta(seconds=10),
        maximum_attempts=5,
        non_retryable_error_types=[
            "GridCrewAuthorizationDenied",
            "GridCrewChecksumMismatch",
            "GridCrewInvalidTaskFact",
            "GridCrewUnsupportedMediaType",
        ],
    )
