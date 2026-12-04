"""Temporal-owned human decision wait, deterministic round winner, and timeout."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from gridcrew_contracts import (
    ApprovalCommandMessage,
    ApprovalWorkflowOutcome,
    CommandProcessingResult,
)
from gridcrew_contracts.task_agent_approval_round import (
    HumanApprovalInput,
    TaskAgentApprovalWorkflowInput,
)
from temporalio import workflow
from temporalio.exceptions import ActivityError, CancelledError, is_cancelled_exception

from gridcrew_temporal_workflows.activity_policy import ActivityOptions, activity_options
from gridcrew_temporal_workflows.constants import (
    APPROVAL_BEGIN_ACTIVITY_NAME,
    APPROVAL_DECIDE_ACTIVITY_NAME,
    APPROVAL_TIMEOUT_ACTIVITY_NAME,
    APPROVAL_WORKFLOW_NAME,
    TASK_CONTROL_TASK_QUEUE,
)


@workflow.defn(name=APPROVAL_WORKFLOW_NAME)
class HumanApprovalWorkflow:
    """One immutable approval round; no browser connection or long Activity is held."""

    def __init__(self) -> None:
        self._request: HumanApprovalInput | None = None
        self._outcome: ApprovalWorkflowOutcome | None = None
        self._decision_lock = asyncio.Lock()
        self._notice_count = 0
        self._closing = False
        self._bounded_activities = False

    @workflow.signal(name="notice")
    def notice(self, command_id: str) -> None:
        # Signal is only a delivery hint. It cannot authorize or decide a round.
        if command_id:
            self._notice_count += 1

    @workflow.run
    async def run(self, request: HumanApprovalInput) -> ApprovalWorkflowOutcome:
        drain_on_cancel = workflow.patched("m2-s5-approval-handler-drain-v1")
        self._bounded_activities = workflow.patched("m2-s5-approval-activity-budgets-v1")
        try:
            return await self._run_round(request)
        except (asyncio.CancelledError, CancelledError, ActivityError) as error:
            if drain_on_cancel and is_cancelled_exception(error):
                self._closing = True
                await asyncio.shield(workflow.wait_condition(workflow.all_handlers_finished))
            raise

    def _options(self) -> ActivityOptions:
        if isinstance(self._request, TaskAgentApprovalWorkflowInput):
            return activity_options("projection", hardened=True, legacy_heartbeat=True)
        return activity_options("projection", hardened=self._bounded_activities)

    async def _run_round(self, request: HumanApprovalInput) -> ApprovalWorkflowOutcome:
        self._request = request
        await workflow.execute_activity(
            APPROVAL_BEGIN_ACTIVITY_NAME,
            request,
            task_queue=TASK_CONTROL_TASK_QUEUE,
            result_type=type(request),
            **self._options(),
        )
        remaining = max(request.deadline_at - workflow.now(), timedelta(0))
        try:
            await workflow.wait_condition(lambda: self._outcome is not None, timeout=remaining)
        except TimeoutError:
            async with self._decision_lock:
                if self._outcome is None:
                    self._outcome = await workflow.execute_activity(
                        APPROVAL_TIMEOUT_ACTIVITY_NAME,
                        request,
                        task_queue=TASK_CONTROL_TASK_QUEUE,
                        result_type=ApprovalWorkflowOutcome,
                        **self._options(),
                    )
        await workflow.wait_condition(workflow.all_handlers_finished)
        if self._outcome is None:
            raise RuntimeError("approval round closed without a durable outcome")
        return self._outcome

    @workflow.update(name="decide")
    async def decide(self, message: ApprovalCommandMessage) -> CommandProcessingResult:
        async with self._decision_lock:
            if self._outcome is not None:
                return CommandProcessingResult(
                    command_id=message.command_id,
                    phase="rejected",
                    result_code="approval_round_closed",
                    result_summary={"round": message.round},
                )
            result: CommandProcessingResult = await workflow.execute_activity(
                APPROVAL_DECIDE_ACTIVITY_NAME,
                message,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                result_type=CommandProcessingResult,
                **self._options(),
            )
            if result.phase == "completed":
                if result.approval_outcome is None:
                    raise RuntimeError("completed approval command has no durable outcome")
                self._outcome = result.approval_outcome
            return result

    @decide.validator
    def validate_decide(self, message: ApprovalCommandMessage) -> None:
        request = self._request
        if (
            self._closing
            or request is None
            or message.tenant_id != request.tenant_id
            or message.task_id != request.task_id
            or message.approval_id != request.approval_id
            or message.round != request.round
        ):
            raise ValueError("approval command targets another round")

    @workflow.query(name="state")
    def state(self) -> dict[str, object]:
        request = self._request
        return {
            "round": request.round if request else None,
            "subject_digest": request.subject_digest if request else None,
            "deadline_at": request.deadline_at.isoformat() if request else None,
            "status": "closed" if self._outcome else "waiting",
            "decision": self._outcome.decision if self._outcome else None,
            "notice_count": self._notice_count,
        }
