"""One deterministic Task kernel, retaining M2 History and a bounded M3 branch."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime, timedelta
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_contracts import (
    ApprovalWorkflowInput,
    ApprovalWorkflowOutcome,
    AuthorizeTaskLifecycleCommandInput,
    CommandProcessingResult,
    CommitApprovedTaskInput,
    CompensateTaskResult,
    CompleteTaskRecoveryCommandInput,
    InputCommandMessage,
    InputRevisionOutcome,
    InspectTaskArtifactResult,
    MarkTaskCompensationPendingInput,
    OpenInputRequestInput,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    StageTaskArtifactResult,
    TaskLifecycleCommandMessage,
    TaskRunContinuation,
    TaskWorkflowInput,
    TaskWorkflowResult,
    approval_subject_digest,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.model_execution import ModelActivityAdmission
from gridcrew_contracts.task_agent import (
    TaskAgentBootstrap,
    TaskAgentDecisionRequest,
    TaskAgentDeliveryAdmission,
    TaskAgentPlan,
    TaskAgentPlanAdmission,
    TaskAgentStepAdmission,
)
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalOpenRequest,
    TaskAgentApprovalPreviewReference,
    TaskAgentApprovalReference,
    task_agent_approval_open_checksum,
)
from gridcrew_contracts.task_agent_approval_execution import (
    TaskAgentApprovalExecution,
    TaskAgentApprovalExecutionAdmission,
    task_agent_approval_execution_checksum,
)
from gridcrew_contracts.task_agent_approval_round import (
    TaskAgentApprovalRoundAdmission,
    TaskAgentApprovalWorkflowInput,
    agent_approval_child_input,
    agent_approval_round_checksum,
)
from gridcrew_contracts.task_agent_checkpoint import (
    TaskAgentCheckpointRequest,
    task_agent_checkpoint_checksum,
    task_agent_restore_checksum,
)
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from gridcrew_contracts.task_agent_escalation import (
    TaskAgentEscalationRequest,
    task_agent_escalation_checksum,
)
from gridcrew_contracts.task_agent_input_opening import (
    TaskAgentInputOpenAdmission,
    TaskAgentInputOpenRequest,
    task_agent_input_open_checksum,
)
from gridcrew_contracts.task_agent_resume import (
    TaskAgentResumeAdmission,
    TaskAgentResumeRequest,
    task_agent_resume_checksum,
)
from gridcrew_contracts.task_agent_review import TaskAgentReviewRequest, task_agent_review_checksum
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewRequest
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import (
    ActivityError,
    ApplicationError,
    CancelledError,
    ChildWorkflowError,
    is_cancelled_exception,
)

from gridcrew_temporal_workflows import task_agent
from gridcrew_temporal_workflows.activity_policy import activity_options
from gridcrew_temporal_workflows.agent_approval_execution import AGENT_APPROVAL_ROUND_QUERY
from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_ACCEPT_INPUT_ACTIVITY_NAME,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CANCEL_ACTIVITY_NAME,
    TASK_COMMIT_APPROVED_ACTIVITY_NAME,
    TASK_COMPENSATE_ACTIVITY_NAME,
    TASK_COMPENSATION_PENDING_ACTIVITY_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_INSPECT_ARTIFACT_ACTIVITY_NAME,
    TASK_OPEN_INPUT_ACTIVITY_NAME,
    TASK_PREPARE_ACTIVITY_NAME,
    TASK_RECORD_RESULT_ACTIVITY_NAME,
    TASK_RECOVERY_ACCEPT_ACTIVITY_NAME,
    TASK_RECOVERY_COMPLETE_ACTIVITY_NAME,
    TASK_REGISTER_RUN_ACTIVITY_NAME,
    TASK_STAGE_ARTIFACT_ACTIVITY_NAME,
    TASK_TIMEOUT_INPUT_ACTIVITY_NAME,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_BUILD,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.continuation import MAX_CONTINUATION_BYTES, should_continue
from gridcrew_temporal_workflows.model_execution import MODEL_ADMISSION_QUERY


@workflow.defn(name=TASK_WORKFLOW_NAME)
class DigitalEmployeeTaskWorkflow:
    """Keep lifecycle, cancellation and ordered capability scheduling in Temporal."""

    def __init__(self) -> None:
        self._phase = "initializing"
        self._human_round: int | None = None
        self._input_request: OpenInputRequestInput | None = None
        self._input_outcome: InputRevisionOutcome | None = None
        self._input_lock = asyncio.Lock()
        self._cleanup_enabled = False
        self._drain_handlers = False
        self._bounded_activities = False
        self._sequenced_projection = False
        self._projection_sequence = 1  # acknowledged Temporal start occupies sequence 1
        self._closing = False
        self._request: TaskWorkflowInput | None = None
        self._lifecycle_lock = asyncio.Lock()
        self._recovery_requested: TaskLifecycleCommandMessage | None = None
        self._recovery_outcome: Literal["compensated", "pending", "manual_handled"] | None = None
        self._manual_handled = False
        self._continue_enabled = False
        self._run_commands = 0
        self._run_input_rounds = 0
        self._continued_registered = False
        self._agent_mode = False
        self._agent_query = task_agent.TaskAgentQueryState()

    @workflow.run
    async def run(self, request: TaskWorkflowInput) -> TaskWorkflowResult:
        self._request = request
        self._cleanup_enabled = workflow.patched("m2-s5-cancellation-compensation-v1")
        self._drain_handlers = workflow.patched("m2-s5-task-handler-drain-v1")
        self._bounded_activities = workflow.patched("m2-s5-task-activity-budgets-v1")
        self._sequenced_projection = workflow.patched("m2-s5-task-projection-order-v1")
        self._continue_enabled = workflow.patched("m2-s6-task-continue-as-new-v1")
        try:
            if request.parent_run_id is not None:
                if (
                    not self._continue_enabled
                    or workflow.info().continued_run_id != request.parent_run_id
                ):
                    raise ApplicationError(
                        "Continuation is not the native child of its parent Run",
                        type="GridCrewInvalidTaskFact",
                        non_retryable=True,
                    )
                self._agent_mode = request.agent_continuation is not None
                await self._register_continued_run(request)
            return await self._run_and_drain(request)
        except (
            asyncio.CancelledError,
            ActivityError,
            ApplicationError,
            CancelledError,
            ChildWorkflowError,
        ) as error:
            cancelled = is_cancelled_exception(error)
            native_cancel_race = (
                not cancelled
                and self._agent_mode
                and workflow.patched("m3-task-agent-native-cancel-race-v1")
                and workflow.cancellation_reason() is not None
            )
            if self._cleanup_enabled and (cancelled or native_cancel_race):
                if request.agent_continuation is not None and not self._continued_registered:
                    # Cancellation may overtake the registration response. Reconcile the
                    # same native parent/child fact before current-generation cleanup.
                    await asyncio.shield(self._register_continued_run(request))
                await asyncio.shield(self._compensate_cancelled_task(request))
            elif (
                self._agent_mode
                and self._agent_query.publication_effect_possible
                and workflow.patched("m3-task-agent-publication-failure-cleanup-v1")
            ):
                await asyncio.shield(self._compensate_cancelled_task(request))
            elif (
                self._agent_mode
                and self._input_request is not None
                and workflow.patched("m3-task-input-failure-cleanup-v1")
            ):
                await asyncio.shield(self._compensate_cancelled_task(request))
            if native_cancel_race:
                # A pending native cancel can make execution proof fail before the
                # Activity receives its heartbeat cancellation. Keep native cancellation
                # and compensation authoritative, rather than closing as a failed Task.
                raise CancelledError("Task cancelled during Agent execution") from None
            raise

    async def _register_continued_run(self, request: TaskWorkflowInput) -> None:
        await workflow.execute_activity(
            TASK_REGISTER_RUN_ACTIVITY_NAME,
            request,
            task_queue=TASK_CONTROL_TASK_QUEUE,
            **activity_options("projection", hardened=True, legacy_heartbeat=True),
            cancellation_type=self._cancellation_type(),
        )
        self._continued_registered = True

    async def _run_and_drain(self, request: TaskWorkflowInput) -> TaskWorkflowResult:
        try:
            result = await self._run_task(request)
        except BaseException:
            if self._drain_handlers:
                self._closing = True
                await workflow.wait_condition(workflow.all_handlers_finished)
            raise
        if self._drain_handlers:
            self._closing = True
            await workflow.wait_condition(workflow.all_handlers_finished)
        return result

    async def _compensate_cancelled_task(self, request: TaskWorkflowInput) -> None:
        self._phase = "compensating"
        await workflow.wait_condition(workflow.all_handlers_finished)
        while True:
            success = await self._attempt_compensation(request)
            if self._recovery_requested is not None:
                self._recovery_outcome = (
                    "manual_handled"
                    if success and self._manual_handled
                    else "compensated"
                    if success
                    else "pending"
                )
            if success:
                self._phase = "manual_handled" if self._manual_handled else "compensated"
                await workflow.wait_condition(workflow.all_handlers_finished)
                return
            # Database state never chooses the next step. Only a live authorized
            # Workflow Update can release this Temporal wait for a fixed retry.
            await workflow.wait_condition(lambda: self._recovery_requested is None)
            await workflow.wait_condition(lambda: self._recovery_requested is not None)
            self._phase = "compensating"

    async def _attempt_compensation(self, request: TaskWorkflowInput) -> bool:
        try:
            completed = await workflow.execute_activity(
                task_agent.COMPENSATE if self._agent_mode else TASK_COMPENSATE_ACTIVITY_NAME,
                self._projection_request(request),
                task_queue=TASK_CONTROL_TASK_QUEUE,
                result_type=CompensateTaskResult,
                schedule_to_close_timeout=timedelta(minutes=10),
                start_to_close_timeout=timedelta(seconds=60),
                heartbeat_timeout=timedelta(seconds=10),
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=1),
                    backoff_coefficient=2,
                    maximum_interval=timedelta(seconds=10),
                    maximum_attempts=6,
                    non_retryable_error_types=["GridCrewInvalidTaskFact"],
                ),
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )
            self._manual_handled = completed.outcome == "manual_handled"
        except ActivityError:
            self._phase = "recording_compensation_pending"
            try:
                await workflow.execute_activity(
                    task_agent.COMPENSATION_PENDING
                    if self._agent_mode
                    else TASK_COMPENSATION_PENDING_ACTIVITY_NAME,
                    MarkTaskCompensationPendingInput(
                        request=self._projection_request(request),
                        failure_code="compensation_activity_failed",
                    ),
                    task_queue=TASK_CONTROL_TASK_QUEUE,
                    **activity_options(
                        "projection", hardened=self._bounded_activities, legacy_heartbeat=True
                    ),
                )
                self._phase = "compensation_pending"
            except ActivityError:
                self._phase = "compensation_pending_projection_unknown"
            return False
        return True

    def _projection_request(self, request: TaskWorkflowInput) -> TaskWorkflowInput:
        if not self._sequenced_projection:
            return request
        self._projection_sequence += 1
        return request.model_copy(update={"projection_sequence": self._projection_sequence})

    def _cancellation_type(self) -> workflow.ActivityCancellationType:
        return (
            workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED
            if self._cleanup_enabled
            else workflow.ActivityCancellationType.TRY_CANCEL
        )

    async def _run_task(self, request: TaskWorkflowInput) -> TaskWorkflowResult:
        if request.agent_continuation is not None:
            prepared = await self._restore_agent(request)
        else:
            prepared = await self._prepare_task(request)
        return await self._run_prepared_task(request, prepared)

    async def _prepare_task(self, request: TaskWorkflowInput) -> PrepareTaskActivityResult:
        prepared: PrepareTaskActivityResult = await workflow.execute_activity(
            TASK_PREPARE_ACTIVITY_NAME,
            self._projection_request(request),
            task_queue=TASK_CONTROL_TASK_QUEUE,
            result_type=PrepareTaskActivityResult,
            **activity_options(
                "verification", hardened=self._bounded_activities, legacy_heartbeat=True
            ),
            cancellation_type=self._cancellation_type(),
        )
        return prepared

    async def _restore_agent(self, request: TaskWorkflowInput) -> PrepareTaskActivityResult:
        ref = request.agent_continuation
        assert ref is not None
        # Completed commands from earlier Runs still return their durable receipt.
        # With no pending request, those receipts never replace current input.
        self._human_round = ref.input_revision - 1
        frame = self._projection_request(request)
        s = self._agent_query
        self._phase = "restoring_agent"
        s.restore_checksum = task_agent_restore_checksum(frame)
        s.restore_activity_id = f"m3-agent-restore-{ref.run_generation}"
        s.restore_deadline, s.restore_generation = ref.deadline, ref.run_generation
        try:
            result: PrepareTaskActivityResult = await workflow.execute_activity(
                task_agent.RESTORE,
                frame,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                result_type=PrepareTaskActivityResult,
                activity_id=s.restore_activity_id,
                **task_agent._options(ref.deadline, "verification"),
                cancellation_type=self._cancellation_type(),
            )
            if result.agent is None or (
                result.agent.inputs.context.input_revision,
                result.input_digest,
                result.agent.inputs.deadline,
            ) != (ref.input_revision, ref.input_digest, ref.deadline):
                raise ApplicationError(
                    "Restored Agent differs from its native continuation",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
            return result
        finally:
            s.restore_checksum, s.restore_activity_id = None, None
            s.restore_deadline, s.restore_generation = None, None

    async def _run_prepared_task(
        self, request: TaskWorkflowInput, prepared: PrepareTaskActivityResult
    ) -> TaskWorkflowResult:
        if prepared.agent is not None:
            if not workflow.patched("m3-task-agent-branch-v1"):
                raise ApplicationError(
                    "Task Agent branch is unavailable for this History",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
            inputs = prepared.agent.inputs
            generation = request.run_generation
            if (
                prepared.task_id,
                inputs.context.scope.tenant_id,
                inputs.context.owner_id,
                inputs.context.input_digest,
                inputs.context.release.checksum,
                inputs.context.run_generation,
            ) != (
                request.task_id,
                request.tenant_id,
                request.task_id,
                prepared.input_digest,
                prepared.employee_release_checksum,
                generation,
            ):
                raise ApplicationError(
                    "Task Agent bootstrap differs from the prepared Task",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
            self._agent_mode = True

            async def input_wait(
                bootstrap: TaskAgentBootstrap,
                decision: TaskAgentDecisionRequest,
                plan: TaskAgentPlan,
            ) -> TaskAgentBootstrap:
                if prepared.requester_principal_id is None:
                    raise ApplicationError(
                        "Task has no controlled input assignee",
                        type="GridCrewInvalidTaskFact",
                        non_retryable=True,
                    )
                return await self._wait_agent_input(
                    request, prepared.requester_principal_id, bootstrap, decision, plan
                )

            result = await task_agent.run_task_agent(
                prepared.agent,
                tenant_id=request.tenant_id,
                task_id=request.task_id,
                state=self._agent_query,
                phase=self._set_agent_phase,
                input_wait=input_wait,
                approval_wait=lambda b, d, p: self._wait_agent_approval(request, b, d, p),
            )
        elif prepared.approval_required:
            result = await self._approved_result(request, prepared)
        else:
            result = await workflow.execute_activity(
                TASK_INSPECT_ARTIFACT_ACTIVITY_NAME,
                self._projection_request(request),
                task_queue=TASK_ARTIFACT_TASK_QUEUE,
                result_type=InspectTaskArtifactResult,
                **activity_options("artifact", hardened=self._bounded_activities),
                cancellation_type=self._cancellation_type(),
            )
        await workflow.execute_activity(
            task_agent.RECORD_RESULT if self._agent_mode else TASK_RECORD_RESULT_ACTIVITY_NAME,
            RecordTaskResultInput(request=self._projection_request(request), result=result),
            task_queue=TASK_CONTROL_TASK_QUEUE,
            result_type=PrepareTaskActivityResult,
            **activity_options(
                "projection", hardened=self._bounded_activities, legacy_heartbeat=True
            ),
            cancellation_type=self._cancellation_type(),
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

    def _set_agent_phase(self, phase: str) -> None:
        self._phase = phase

    def _agent_approval_deadline(self) -> datetime:
        return workflow.now() + timedelta(days=1)

    async def _wait_agent_approval(
        self,
        request: TaskWorkflowInput,
        bootstrap: TaskAgentBootstrap,
        decision: TaskAgentDecisionRequest,
        plan: TaskAgentPlan,
    ) -> TaskAgentApprovalExecution | TaskAgentBootstrap:
        assignment = bootstrap.human_approval
        if assignment is None:
            raise ApplicationError(
                "Task has no fixed independent human assignment",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        state, inputs = self._agent_query, decision.inputs
        opening = TaskAgentApprovalOpenRequest(
            decision=decision,
            plan_checksum=hashlib.sha256(assembly_bytes(plan.model_dump(mode="json"))).hexdigest(),
            round=1,
            approver_principal_id=assignment.approver_principal_id,
            escalation_principal_id=assignment.escalation_principal_id,
            deadline_at=self._agent_approval_deadline(),
            correlation_id=request.correlation_id,
            trace_id=request.trace_id,
        )
        if plan.preview_requirements is not None:
            if not workflow.patched(task_agent.PUBLICATION_PREVIEW_PATCH):
                raise ApplicationError(
                    "Task build has no governed publication preview path",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
            for requirement in plan.preview_requirements:
                preview = TaskPublicationPreviewRequest(opening=opening, requirement=requirement)
                self._phase = "previewing_agent_publication"
                state.publication_preview_checksum = preview.checksum
                state.publication_preview_activity_id = (
                    f"m3-publication-preview-{inputs.context.input_revision}-{requirement.step_key}"
                )
                state.publication_preview_deadline = inputs.deadline
                state.publication_preview_generation = inputs.context.run_generation
                options = task_agent._step_options(inputs.deadline)
                # An unknown GET consumes its dispatch slot. No automatic resend is
                # licensed by another Activity attempt or an empty result projection.
                options["retry_policy"] = RetryPolicy(maximum_attempts=1)
                try:
                    captured = await workflow.execute_activity(
                        task_agent.PUBLICATION_PREVIEW,
                        preview,
                        result_type=TaskAgentApprovalPreviewReference,
                        task_queue=TASK_TOOL_TASK_QUEUE,
                        activity_id=state.publication_preview_activity_id,
                        **options,
                        cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
                    )
                    captured = TaskAgentApprovalPreviewReference.model_validate(
                        captured.model_dump()
                    )
                    if (
                        captured.tool != requirement.capability
                        or captured.operation_id != preview.publication_operation_id
                        or captured.expires_at != opening.deadline_at
                        or captured.expires_at <= workflow.now()
                    ):
                        raise ApplicationError(
                            "Preview differs from the exact Task write step",
                            type="GridCrewInvalidTaskFact",
                            non_retryable=True,
                        )
                finally:
                    state.publication_preview_checksum = None
                    state.publication_preview_activity_id = None
                    state.publication_preview_deadline = None
                    state.publication_preview_generation = None
        self._phase = "preparing_agent_approval"
        state.approval_open_checksum = task_agent_approval_open_checksum(opening)
        state.approval_open_activity_id = f"m3-approval-prepare-{inputs.context.input_revision}"
        state.approval_open_deadline, state.approval_open_generation = (
            inputs.deadline,
            inputs.context.run_generation,
        )
        try:
            reference = await workflow.execute_activity(
                task_agent.PREPARE_APPROVAL,
                opening,
                result_type=TaskAgentApprovalReference,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activity_id=state.approval_open_activity_id,
                **task_agent._options(inputs.deadline, "verification"),
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )
            reference = TaskAgentApprovalReference.model_validate(reference.model_dump())
            child_request = agent_approval_child_input(opening, reference)
        finally:
            state.approval_open_checksum, state.approval_open_activity_id = None, None
            state.approval_open_deadline, state.approval_open_generation = None, None
        paused = workflow.now()
        credit = (inputs.deadline - paused) // timedelta(microseconds=1)
        if credit <= 0:
            raise ApplicationError(
                "Task automatic credit exhausted before approval",
                type="GridCrewAgentLimit",
                non_retryable=True,
            )
        try:
            while True:
                self._phase, self._human_round = "waiting_agent_approval", child_request.round
                state.approval_round = child_request
                child = await workflow.start_child_workflow(
                    APPROVAL_WORKFLOW_NAME,
                    child_request,
                    id=child_request.child_workflow_id,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    result_type=ApprovalWorkflowOutcome,
                    cancellation_type=workflow.ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
                )
                outcome = ApprovalWorkflowOutcome.model_validate((await child).model_dump())
                if (outcome.approval_id, outcome.round, outcome.subject_digest) != (
                    child_request.approval_id,
                    child_request.round,
                    child_request.subject_digest,
                ):
                    raise ApplicationError(
                        "Approval outcome differs from its exact Task subject",
                        type="GridCrewInvalidTaskFact",
                        non_retryable=True,
                    )
                if outcome.decision == "timed_out" and workflow.patched(
                    task_agent.ESCALATION_PATCH
                ):
                    if (
                        child_request.round == 1
                        and child_request.escalation_principal_id is not None
                    ):
                        first_run_id = child.first_execution_run_id
                        if first_run_id is None:
                            raise ApplicationError(
                                "Timed out child has no physical identity",
                                type="GridCrewInvalidTaskFact",
                                non_retryable=True,
                            )
                        opening, child_request, reference = await self._escalate_agent_approval(
                            opening, child_request, outcome, first_run_id, paused
                        )
                        continue
                    self._phase = (
                        "blocked_no_escalation"
                        if child_request.round == 1
                        else "blocked_escalation_expired"
                    )
                    await workflow.wait_condition(lambda: False)
                if outcome.decision == "changes_requested" and workflow.patched(
                    task_agent.REVIEW_PATCH
                ):
                    child_run_id = child.first_execution_run_id
                    if child_run_id is None:
                        raise ApplicationError(
                            "Review child has no actual execution identity",
                            type="GridCrewInvalidTaskFact",
                            non_retryable=True,
                        )
                    return await self._resume_agent_review(
                        request, bootstrap, child_request, outcome, child_run_id, paused, credit
                    )
                if outcome.decision not in {"approved", "conditionally_approved"}:
                    raise ApplicationError(
                        "Task approval did not authorize this plan",
                        type="GridCrewAgentInterventionRequired",
                        non_retryable=True,
                    )
                resumed = workflow.now()
                conditions = outcome.conditions
                child_run_id = child.first_execution_run_id
                if child_run_id is None:
                    raise ApplicationError(
                        "Approval child has no actual execution identity",
                        type="GridCrewInvalidTaskFact",
                        non_retryable=True,
                    )
                result = TaskAgentApprovalExecution(
                    approval_id=reference.approval_id,
                    round=reference.round,
                    subject_digest=reference.subject_checksum,
                    preparation_operation_id=reference.operation_id,
                    preparation_checksum=reference.document_checksum,
                    plan_checksum=opening.plan_checksum,
                    child_workflow_id=child_request.child_workflow_id,
                    child_run_id=child_run_id,
                    outcome_checksum=hashlib.sha256(
                        assembly_bytes(outcome.model_dump(mode="json"))
                    ).hexdigest(),
                    original_deadline=inputs.deadline,
                    approval_deadline=child_request.deadline_at,
                    paused_at=paused,
                    resumed_at=resumed,
                    remaining_microseconds=credit,
                    deadline=min(
                        resumed + timedelta(microseconds=credit), child_request.deadline_at
                    ),
                    max_output_bytes=conditions.max_output_bytes if conditions else None,
                    require_source_checksum=conditions.require_source_checksum
                    if conditions
                    else None,
                    escalation_origin=reference.escalation_origin,
                )
                state.approval_execution = result
                return result
        finally:
            state.approval_round = None

    async def _escalate_agent_approval(
        self,
        opening: TaskAgentApprovalOpenRequest,
        source: TaskAgentApprovalWorkflowInput,
        outcome: ApprovalWorkflowOutcome,
        child_run_id: str,
        paused: datetime,
    ) -> tuple[
        TaskAgentApprovalOpenRequest, TaskAgentApprovalWorkflowInput, TaskAgentApprovalReference
    ]:
        frame = TaskAgentEscalationRequest(
            source=source,
            outcome=outcome,
            child_run_id=child_run_id,
            original_deadline=opening.decision.inputs.deadline,
            paused_at=paused,
            selected_at=workflow.now(),
            deadline_at=self._agent_approval_deadline(),
        )
        state = self._agent_query
        self._phase = "preparing_agent_escalation"
        state.escalation_checksum = task_agent_escalation_checksum(frame)
        state.escalation_activity_id = (
            f"m3-approval-escalate-{opening.decision.inputs.context.input_revision}"
        )
        state.escalation_deadline, state.escalation_generation = (
            frame.control_deadline,
            source.parent.run_generation,
        )
        try:
            result = await workflow.execute_activity(
                task_agent.ESCALATE_APPROVAL,
                frame,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                result_type=TaskAgentApprovalReference,
                activity_id=state.escalation_activity_id,
                **task_agent._options(frame.control_deadline, "verification"),
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )
            reference = TaskAgentApprovalReference.model_validate(result.model_dump())
            if reference.escalation_origin != frame.origin():
                raise ApplicationError(
                    "Escalation reference differs from its actual timeout",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
            opening = opening.model_copy(
                update={
                    "round": 2,
                    "approver_principal_id": source.escalation_principal_id,
                    "escalation_principal_id": None,
                    "deadline_at": frame.deadline_at,
                }
            )
            return opening, agent_approval_child_input(opening, reference), reference
        except ActivityError as error:
            cause = error.cause
            if isinstance(cause, ApplicationError) and cause.type in {
                "GridCrewAuthorizationDenied",
                "GridCrewInvalidTaskFact",
            }:
                self._phase = "blocked_escalation_unavailable"
                await workflow.wait_condition(lambda: False)
            raise
        finally:
            state.escalation_checksum, state.escalation_activity_id = None, None
            state.escalation_deadline, state.escalation_generation = None, None

    async def _resume_agent_review(
        self,
        request: TaskWorkflowInput,
        bootstrap: TaskAgentBootstrap,
        child_request: TaskAgentApprovalWorkflowInput,
        outcome: ApprovalWorkflowOutcome,
        child_run_id: str,
        paused: datetime,
        credit: int,
    ) -> TaskAgentBootstrap:
        resumed = workflow.now()
        frame = TaskAgentReviewRequest(
            previous=bootstrap,
            frame=child_request,
            outcome=outcome,
            child_run_id=child_run_id,
            paused_at=paused,
            resumed_at=resumed,
            remaining_microseconds=credit,
            deadline=resumed + timedelta(microseconds=credit),
        )
        state = self._agent_query
        self._phase = "recording_agent_review"
        state.review_checksum = task_agent_review_checksum(frame)
        state.review_activity_id = f"m3-review-input-{bootstrap.inputs.context.input_revision}"
        state.review_deadline, state.review_generation = (
            frame.deadline,
            bootstrap.inputs.context.run_generation,
        )
        try:
            revision = await workflow.execute_activity(
                task_agent.REVIEW_INPUT,
                frame,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                result_type=InputRevisionOutcome,
                activity_id=state.review_activity_id,
                **task_agent._options(frame.deadline, "verification"),
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )
            revision = InputRevisionOutcome.model_validate(revision.model_dump())
            if (revision.round, revision.revision, revision.submitted_by) != (
                bootstrap.inputs.context.input_revision,
                1,
                outcome.decided_by,
            ):
                raise ApplicationError(
                    "Review input differs from its actual human outcome",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
        finally:
            state.review_checksum, state.review_activity_id = None, None
            state.review_deadline, state.review_generation = None, None
        self._run_input_rounds += 1
        # Review projection and preparation consume the preserved automatic credit.
        # The full human wait is never charged again and no new Task budget is granted.
        return await self._resume_agent_revision(
            request, bootstrap, revision, paused, resumed, credit
        )

    @workflow.query(name=task_agent.APPROVAL_EXECUTION_QUERY)
    def agent_approval_execution_admission(self) -> TaskAgentApprovalExecutionAdmission:
        ref = self._agent_query.approval_execution
        generation = (
            self._agent_query.step_generation
            if self._phase == "executing_agent_capability"
            else self._agent_query.delivery_generation
        )
        if (
            ref is None
            or generation is None
            or self._phase
            not in {
                "executing_agent_capability",
                "delivering_agent_result",
            }
        ):
            raise ApplicationError(
                "Task has no current approved execution",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        return TaskAgentApprovalExecutionAdmission(
            reference_checksum=task_agent_approval_execution_checksum(ref),
            workflow_build_id=TASK_WORKFLOW_BUILD,
            run_generation=generation,
            deadline=ref.deadline,
            cancel_requested=self._closing or workflow.cancellation_reason() is not None,
        )

    async def _wait_agent_input(
        self,
        request: TaskWorkflowInput,
        assignee: UUID,
        bootstrap: TaskAgentBootstrap,
        decision: TaskAgentDecisionRequest,
        plan: TaskAgentPlan,
    ) -> TaskAgentBootstrap:
        inputs, state = bootstrap.inputs, self._agent_query
        opening = TaskAgentInputOpenRequest(
            decision=decision,
            plan_checksum=hashlib.sha256(assembly_bytes(plan.model_dump(mode="json"))).hexdigest(),
            input_round=inputs.context.input_revision,
            assignee_principal_id=assignee,
            deadline_at=workflow.now() + timedelta(days=1),
            correlation_id=request.correlation_id,
            trace_id=request.trace_id,
        )
        opened = opening.opened_input()
        self._input_outcome = None
        # Publish the expected round before scheduling the writer. An authorized Update
        # may complete after its commit and before the opening Activity response arrives.
        self._input_request, self._human_round = opened, opened.round
        self._phase = (
            "opening_agent_handoff" if plan.disposition == "handoff" else "opening_agent_input"
        )
        state.input_open_checksum = task_agent_input_open_checksum(opening)
        state.input_open_activity_id = f"m3-input-open-{opened.round}-{inputs.context.logical_step}"
        state.input_open_deadline, state.input_open_generation = (
            inputs.deadline,
            inputs.context.run_generation,
        )
        try:
            actual: OpenInputRequestInput = await workflow.execute_activity(
                task_agent.OPEN_INPUT,
                opening,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                result_type=OpenInputRequestInput,
                activity_id=state.input_open_activity_id,
                **task_agent._options(inputs.deadline, "verification"),
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )
            if OpenInputRequestInput.model_validate(actual.model_dump()) != opened:
                raise ValueError("Input opening differs from its original Task frame")
        finally:
            state.input_open_checksum, state.input_open_activity_id = None, None
            state.input_open_deadline, state.input_open_generation = None, None
        paused = workflow.now()
        credit = (inputs.deadline - paused) // timedelta(microseconds=1)
        if credit <= 0:
            raise ApplicationError(
                "Task automatic time credit exhausted before human wait",
                type="GridCrewAgentLimit",
                non_retryable=True,
            )
        self._phase = "waiting_agent_handoff" if plan.disposition == "handoff" else "waiting_input"
        try:
            await workflow.wait_condition(
                lambda: self._input_outcome is not None,
                timeout=max(opened.deadline_at - workflow.now(), timedelta(0)),
            )
        except TimeoutError:
            async with self._input_lock:
                if self._input_outcome is None:
                    await workflow.execute_activity(
                        TASK_TIMEOUT_INPUT_ACTIVITY_NAME,
                        opened,
                        task_queue=TASK_CONTROL_TASK_QUEUE,
                        result_type=OpenInputRequestInput,
                        **activity_options("projection", hardened=self._bounded_activities),
                    )
                    raise ApplicationError(
                        "Task input request timed out without an accepted revision",
                        type="GridCrewInputTimedOut",
                        non_retryable=True,
                    ) from None
        async with self._input_lock:
            revision = self._resolved_input()
            self._input_request = None
        self._run_input_rounds += 1
        resumed = workflow.now()
        return await self._resume_agent_revision(
            request, bootstrap, revision, paused, resumed, credit
        )

    async def _resume_agent_revision(
        self,
        request: TaskWorkflowInput,
        bootstrap: TaskAgentBootstrap,
        revision: InputRevisionOutcome,
        paused: datetime,
        resumed: datetime,
        credit: int,
    ) -> TaskAgentBootstrap:
        inputs, state = bootstrap.inputs, self._agent_query
        frame = TaskAgentResumeRequest(
            request=self._projection_request(request),
            previous=bootstrap,
            revision=revision,
            paused_at=paused,
            resumed_at=resumed,
            remaining_microseconds=credit,
            deadline=resumed + timedelta(microseconds=credit),
        )
        self._phase = "preparing_agent_revision"
        state.resume_checksum = task_agent_resume_checksum(frame)
        state.resume_activity_id = f"m3-input-resume-{revision.round}"
        state.resume_deadline, state.resume_generation = (
            frame.deadline,
            inputs.context.run_generation,
        )
        try:
            result: TaskAgentBootstrap = await workflow.execute_activity(
                task_agent.RESUME_INPUT,
                frame,
                result_type=TaskAgentBootstrap,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activity_id=state.resume_activity_id,
                **task_agent._options(frame.deadline, "verification"),
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )
            result = TaskAgentBootstrap.model_validate(result.model_dump())
            frame.validate_bootstrap(result)
            await self._continue_agent_checkpoint(request, result)
            return result
        finally:
            state.resume_checksum, state.resume_activity_id = None, None
            state.resume_deadline, state.resume_generation = None, None

    async def _continue_agent_checkpoint(
        self, request: TaskWorkflowInput, bootstrap: TaskAgentBootstrap
    ) -> None:
        if not workflow.patched(task_agent.CONTINUE_PATCH):
            return
        info = workflow.info()
        if not should_continue(
            history_events=info.get_current_history_length(),
            history_bytes=info.get_current_history_size(),
            input_rounds=self._run_input_rounds,
            commands=self._run_commands,
            suggested=info.is_continue_as_new_suggested(),
        ):
            return
        frame = TaskAgentCheckpointRequest(request=request, bootstrap=bootstrap)
        s = self._agent_query
        self._phase = "checkpointing_agent"
        s.checkpoint_checksum = task_agent_checkpoint_checksum(frame)
        s.checkpoint_activity_id = f"m3-agent-checkpoint-{bootstrap.inputs.context.input_revision}"
        s.checkpoint_deadline, s.checkpoint_generation = (
            bootstrap.inputs.deadline,
            request.run_generation,
        )
        try:
            ref: TaskAgentContinuation = await workflow.execute_activity(
                task_agent.CHECKPOINT,
                frame,
                result_type=TaskAgentContinuation,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activity_id=s.checkpoint_activity_id,
                **task_agent._options(bootstrap.inputs.deadline, "verification"),
                cancellation_type=self._cancellation_type(),
            )
            c = bootstrap.inputs.context
            if (
                ref.run_generation,
                ref.parent_run_id,
                ref.input_revision,
                ref.input_digest,
                ref.deadline,
            ) != (
                c.run_generation + 1,
                info.run_id,
                c.input_revision,
                c.input_digest,
                bootstrap.inputs.deadline,
            ):
                raise ApplicationError(
                    "Agent checkpoint differs from the prepared current input",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
        finally:
            s.checkpoint_checksum, s.checkpoint_activity_id = None, None
            s.checkpoint_deadline, s.checkpoint_generation = None, None
        self._closing, self._phase = True, "continuing_as_new"
        await workflow.wait_condition(workflow.all_handlers_finished)
        if workflow.cancellation_reason() is not None:
            raise CancelledError("Task cancelled before native Agent continuation")
        carried = request.model_copy(
            update={"projection_sequence": None, "continuation": None, "agent_continuation": ref}
        )
        if len(carried.model_dump_json().encode()) > MAX_CONTINUATION_BYTES:
            raise ApplicationError(
                "Agent continuation exceeds its reference payload budget",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        workflow.continue_as_new(carried)

    def _agent_control_admission(self, category: str, phase: str) -> TaskAgentPlanAdmission:
        s = self._agent_query
        checksum, activity_id, deadline, generation = (
            getattr(s, f"{category}_{k}")
            for k in ("checksum", "activity_id", "deadline", "generation")
        )
        if self._phase != phase or any(
            v is None for v in (checksum, activity_id, deadline, generation)
        ):
            raise ApplicationError(
                "Task has no current Agent continuation Activity",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        return TaskAgentPlanAdmission(
            request_checksum=checksum,
            activity_id=activity_id,
            deadline=deadline,
            run_generation=generation,
            workflow_build_id=TASK_WORKFLOW_BUILD,
            cancel_requested=self._closing or workflow.cancellation_reason() is not None,
        )

    @workflow.query(name=task_agent.CHECKPOINT_ADMISSION_QUERY)
    def agent_checkpoint_admission(self) -> TaskAgentPlanAdmission:
        return self._agent_control_admission("checkpoint", "checkpointing_agent")

    @workflow.query(name=task_agent.APPROVAL_OPEN_ADMISSION_QUERY)
    def agent_approval_prepare_admission(self) -> TaskAgentPlanAdmission:
        return self._agent_control_admission("approval_open", "preparing_agent_approval")

    @workflow.query(name=task_agent.PUBLICATION_PREVIEW_ADMISSION_QUERY)
    def publication_preview_admission(self) -> TaskAgentPlanAdmission:
        return self._agent_control_admission("publication_preview", "previewing_agent_publication")

    @workflow.query(name=task_agent.ESCALATION_ADMISSION_QUERY)
    def agent_escalation_admission(self) -> TaskAgentPlanAdmission:
        return self._agent_control_admission("escalation", "preparing_agent_escalation")

    @workflow.query(name=task_agent.REVIEW_ADMISSION_QUERY)
    def agent_review_admission(self) -> TaskAgentPlanAdmission:
        return self._agent_control_admission("review", "recording_agent_review")

    @workflow.query(name=AGENT_APPROVAL_ROUND_QUERY)
    def agent_approval_round_admission(self) -> TaskAgentApprovalRoundAdmission:
        request = self._agent_query.approval_round
        if request is None or self._phase != "waiting_agent_approval":
            raise ApplicationError(
                "Task has no current Agent human approval round",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        return TaskAgentApprovalRoundAdmission(
            request_checksum=agent_approval_round_checksum(request),
            child_workflow_id=request.child_workflow_id,
            workflow_build_id=TASK_WORKFLOW_BUILD,
            run_generation=request.parent.run_generation,
            deadline_at=request.deadline_at,
            cancel_requested=self._closing or workflow.cancellation_reason() is not None,
        )

    @workflow.query(name=task_agent.RESTORE_ADMISSION_QUERY)
    def agent_restore_admission(self) -> TaskAgentPlanAdmission:
        return self._agent_control_admission("restore", "restoring_agent")

    @workflow.query(name=task_agent.RESUME_ADMISSION_QUERY)
    def agent_resume_admission(self) -> TaskAgentResumeAdmission:
        s = self._agent_query
        if self._phase != "preparing_agent_revision" or any(
            v is None
            for v in (
                s.resume_checksum,
                s.resume_activity_id,
                s.resume_deadline,
                s.resume_generation,
            )
        ):
            raise ApplicationError(
                "Task has no current input resume Activity",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        assert s.resume_checksum is not None and s.resume_activity_id is not None
        assert s.resume_deadline is not None and s.resume_generation is not None
        return TaskAgentResumeAdmission(
            request_checksum=s.resume_checksum,
            activity_id=s.resume_activity_id,
            workflow_build_id=TASK_WORKFLOW_BUILD,
            run_generation=s.resume_generation,
            deadline=s.resume_deadline,
            cancel_requested=self._closing or workflow.cancellation_reason() is not None,
        )

    @workflow.query(name=MODEL_ADMISSION_QUERY)
    def model_admission(self) -> ModelActivityAdmission:
        state = self._agent_query
        if state.inputs is None or state.activity_id is None or self._phase != "model_step":
            raise ApplicationError(
                "Task has no active cognition step",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        return ModelActivityAdmission(
            phase="model_step",
            inputs=state.inputs,
            activity_id=state.activity_id,
            workflow_build_id=TASK_WORKFLOW_BUILD,
            cancel_requested=self._closing,
        )

    @workflow.query(name=task_agent.PLAN_ADMISSION_QUERY)
    def agent_plan_admission(self) -> TaskAgentPlanAdmission:
        state = self._agent_query
        if (
            self._phase != "loading_agent_plan"
            or state.plan_request_checksum is None
            or state.plan_activity_id is None
            or state.plan_deadline is None
            or state.plan_generation is None
        ):
            raise ApplicationError(
                "Task has no active Agent plan read",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        return TaskAgentPlanAdmission(
            request_checksum=state.plan_request_checksum,
            activity_id=state.plan_activity_id,
            workflow_build_id=TASK_WORKFLOW_BUILD,
            run_generation=state.plan_generation,
            deadline=state.plan_deadline,
            cancel_requested=self._closing,
        )

    @workflow.query(name=task_agent.STEP_ADMISSION_QUERY)
    def agent_step_admission(self) -> TaskAgentStepAdmission:
        state = self._agent_query
        if (
            self._phase != "executing_agent_capability"
            or state.step_request_checksum is None
            or state.step_activity_id is None
            or state.step_deadline is None
            or state.step_generation is None
        ):
            raise ApplicationError(
                "Task has no active Agent capability step",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        return TaskAgentStepAdmission(
            request_checksum=state.step_request_checksum,
            activity_id=state.step_activity_id,
            workflow_build_id=TASK_WORKFLOW_BUILD,
            run_generation=state.step_generation,
            deadline=state.step_deadline,
            cancel_requested=self._closing,
            task_queue=state.step_task_queue,
        )

    @workflow.query(name=task_agent.STEP_ADMISSION_QUERY_V2)
    def agent_step_admission_v2(self, activity_id: str) -> TaskAgentStepAdmission:
        state = self._agent_query
        entry = state.step_admissions.get(activity_id)
        if self._phase != "executing_agent_capability" or entry is None:
            raise ApplicationError(
                "Task has no exact pending Agent capability step",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        return entry.model_copy(update={"cancel_requested": self._closing})

    @workflow.query(name=task_agent.DELIVERY_ADMISSION_QUERY)
    def agent_delivery_admission(self) -> TaskAgentDeliveryAdmission:
        state = self._agent_query
        if (
            self._phase != "delivering_agent_result"
            or state.delivery_request_checksum is None
            or state.delivery_activity_id is None
            or state.delivery_deadline is None
            or state.delivery_generation is None
        ):
            raise ApplicationError(
                "Task has no pending Agent delivery",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        return TaskAgentDeliveryAdmission(
            request_checksum=state.delivery_request_checksum,
            activity_id=state.delivery_activity_id,
            workflow_build_id=TASK_WORKFLOW_BUILD,
            run_generation=state.delivery_generation,
            deadline=state.delivery_deadline,
            cancel_requested=self._closing,
        )

    @workflow.query(name=task_agent.INPUT_OPEN_ADMISSION_QUERY)
    def agent_input_open_admission(self) -> TaskAgentInputOpenAdmission:
        state = self._agent_query
        if (
            self._phase not in {"opening_agent_input", "opening_agent_handoff"}
            or state.input_open_checksum is None
            or state.input_open_activity_id is None
            or state.input_open_deadline is None
            or state.input_open_generation is None
        ):
            raise ApplicationError(
                "Task has no pending Agent input opening",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        return TaskAgentInputOpenAdmission(
            request_checksum=state.input_open_checksum,
            activity_id=state.input_open_activity_id,
            workflow_build_id=TASK_WORKFLOW_BUILD,
            run_generation=state.input_open_generation,
            deadline=state.input_open_deadline,
            cancel_requested=self._closing or workflow.cancellation_reason() is not None,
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
            **activity_options("artifact", hardened=self._bounded_activities),
            cancellation_type=self._cancellation_type(),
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
        continuation = request.continuation
        if continuation is not None:
            if (
                stage.source_checksum != continuation.source_checksum
                or stage.output_checksum != continuation.output_checksum
                or stage.output_size_bytes != continuation.output_size_bytes
            ):
                raise ApplicationError(
                    "Continued Task input bytes no longer match its staged result",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
            round_number = continuation.approval_round
            input_round = continuation.input_round
            approver_id = continuation.approver_principal_id
            current_input_digest = continuation.input_digest
            input_revision_id = continuation.input_revision_id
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
                cancellation_type=workflow.ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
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
                    CommitApprovedTaskInput(
                        request=self._projection_request(request), stage=stage, approval=outcome
                    ),
                    task_queue=TASK_ARTIFACT_TASK_QUEUE,
                    result_type=InspectTaskArtifactResult,
                    **activity_options("artifact", hardened=self._bounded_activities),
                    cancellation_type=self._cancellation_type(),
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
                    **activity_options("projection", hardened=self._bounded_activities),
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
                                **activity_options("projection", hardened=self._bounded_activities),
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
                self._run_input_rounds += 1
                if self._continue_enabled:
                    await self._continue_at_input_checkpoint(
                        request,
                        TaskRunContinuation(
                            run_generation=(continuation.run_generation + 1 if continuation else 2),
                            parent_run_id=workflow.info().run_id,
                            approval_round=round_number,
                            input_round=input_round,
                            approver_principal_id=approver_id,
                            input_digest=current_input_digest,
                            input_revision_id=revision.revision_id,
                            source_checksum=stage.source_checksum,
                            output_checksum=stage.output_checksum,
                            output_size_bytes=stage.output_size_bytes,
                        ),
                    )
                continue
            if outcome.decision == "timed_out":
                self._phase = "blocked_escalation_expired"
                await workflow.wait_condition(lambda: False)
            raise ApplicationError(
                "Approval rejected result delivery",
                type="GridCrewApprovalRejected",
                non_retryable=True,
            )

    async def _continue_at_input_checkpoint(
        self, request: TaskWorkflowInput, continuation: TaskRunContinuation
    ) -> None:
        info = workflow.info()
        if not should_continue(
            history_events=info.get_current_history_length(),
            history_bytes=info.get_current_history_size(),
            input_rounds=self._run_input_rounds,
            commands=self._run_commands,
            suggested=info.is_continue_as_new_suggested(),
        ):
            return
        self._closing = True
        self._phase = "continuing_as_new"
        await workflow.wait_condition(workflow.all_handlers_finished)
        carried = request.model_copy(
            update={"projection_sequence": None, "continuation": continuation}
        )
        if len(carried.model_dump_json().encode()) > MAX_CONTINUATION_BYTES:
            raise ApplicationError(
                "Task continuation exceeds its reference-only payload budget",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        workflow.continue_as_new(carried)

    @workflow.query(name="state")
    def state(self) -> dict[str, object]:
        return {
            "phase": self._phase,
            # Observational only: highest issued projection sequence, not an
            # authorization or instruction to advance SQL/business state.
            "projection_sequence": self._projection_sequence,
            "human_round": self._human_round,
            "input_round": self._input_request.round if self._input_request else None,
            "run_generation": self._request.run_generation if self._request else 1,
        }

    def _resolved_input(self) -> InputRevisionOutcome:
        if self._input_outcome is None:
            raise RuntimeError("input wait closed without a durable revision")
        return self._input_outcome

    @workflow.update(name="request_cancel")
    async def request_cancel(self, message: TaskLifecycleCommandMessage) -> CommandProcessingResult:
        async with self._lifecycle_lock:
            result: CommandProcessingResult = await workflow.execute_activity(
                TASK_CANCEL_ACTIVITY_NAME,
                message,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                result_type=CommandProcessingResult,
                schedule_to_close_timeout=timedelta(minutes=1),
                start_to_close_timeout=timedelta(seconds=15 if self._bounded_activities else 30),
                heartbeat_timeout=(None if self._bounded_activities else timedelta(seconds=10)),
                retry_policy=_retry_policy(),
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )
            return result

    @request_cancel.validator
    def validate_cancel(self, message: TaskLifecycleCommandMessage) -> None:
        self._validate_lifecycle(message, "cancel")
        if self._closing:
            raise ValueError("Task is closing or already cancelling")

    @workflow.update(name="resume_compensation")
    async def resume_compensation(
        self,
        message: TaskLifecycleCommandMessage,
    ) -> CommandProcessingResult:
        async with self._lifecycle_lock:
            result: CommandProcessingResult = await workflow.execute_activity(
                TASK_RECOVERY_ACCEPT_ACTIVITY_NAME,
                AuthorizeTaskLifecycleCommandInput(
                    message=message,
                    compensation_pending=(
                        self._phase
                        in {"compensation_pending", "compensation_pending_projection_unknown"}
                    ),
                ),
                task_queue=TASK_CONTROL_TASK_QUEUE,
                result_type=CommandProcessingResult,
                schedule_to_close_timeout=timedelta(seconds=30),
                start_to_close_timeout=timedelta(seconds=10),
                retry_policy=RetryPolicy(
                    maximum_attempts=3, non_retryable_error_types=["GridCrewInvalidTaskFact"]
                ),
            )
            if result.phase != "accepted":
                return result
            self._recovery_outcome = None
            self._recovery_requested = message
            await workflow.wait_condition(lambda: self._recovery_outcome is not None)
            outcome = self._resolved_recovery_outcome()
            try:
                completed: CommandProcessingResult = await workflow.execute_activity(
                    TASK_RECOVERY_COMPLETE_ACTIVITY_NAME,
                    CompleteTaskRecoveryCommandInput(message=message, outcome=outcome),
                    task_queue=TASK_CONTROL_TASK_QUEUE,
                    result_type=CommandProcessingResult,
                    schedule_to_close_timeout=timedelta(minutes=1),
                    start_to_close_timeout=timedelta(seconds=15),
                    retry_policy=_retry_policy(),
                )
                return completed
            finally:
                self._recovery_requested = None

    @resume_compensation.validator
    def validate_recovery(self, message: TaskLifecycleCommandMessage) -> None:
        self._validate_lifecycle(message, "resume_compensation")

    def _resolved_recovery_outcome(self) -> Literal["compensated", "pending", "manual_handled"]:
        if self._recovery_outcome is None:
            raise RuntimeError("recovery finished without its outcome")
        return self._recovery_outcome

    def _validate_lifecycle(self, message: TaskLifecycleCommandMessage, command_type: str) -> None:
        request = self._request
        if (
            not self._cleanup_enabled
            or request is None
            or (
                message.tenant_id != request.tenant_id
                or message.task_id != request.task_id
                or message.command_type != command_type
            )
        ):
            raise ValueError("lifecycle command targets another Task or unsupported Workflow")

    @workflow.update(name="provide_input")
    async def provide_input(self, message: InputCommandMessage) -> CommandProcessingResult:
        async with self._input_lock:
            result: CommandProcessingResult = await workflow.execute_activity(
                TASK_ACCEPT_INPUT_ACTIVITY_NAME,
                message,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                result_type=CommandProcessingResult,
                **activity_options("projection", hardened=self._bounded_activities),
            )
            self._run_commands += 1
            if result.phase == "completed":
                if result.input_revision is None:
                    raise RuntimeError("completed input command has no durable revision")
                if not self._continue_enabled or (
                    self._input_request is not None and message.round == self._input_request.round
                ):
                    self._input_outcome = result.input_revision
            return result

    @provide_input.validator
    def validate_provide_input(self, message: InputCommandMessage) -> None:
        opened = self._input_request
        if (
            self._closing
            or self._request is None
            or message.tenant_id != self._request.tenant_id
            or message.task_id != self._request.task_id
            or (not self._continue_enabled and (opened is None or message.round != opened.round))
            or (
                self._continue_enabled
                and message.round > (opened.round if opened else self._human_round or 0)
            )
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
