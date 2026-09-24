"""Temporal-owned human decision wait, deterministic round winner, and timeout."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from gridcrew_contracts import (
    ApprovalCommandMessage,
    ApprovalWorkflowInput,
    ApprovalWorkflowOutcome,
    CommandProcessingResult,
)
from temporalio import workflow
from temporalio.common import RetryPolicy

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
        self._request: ApprovalWorkflowInput | None = None
        self._outcome: ApprovalWorkflowOutcome | None = None
        self._decision_lock = asyncio.Lock()
        self._notice_count = 0

    @workflow.signal(name="notice")
    def notice(self, command_id: str) -> None:
        # Signal is only a delivery hint. It cannot authorize or decide a round.
        if command_id:
            self._notice_count += 1

    @workflow.run
    async def run(self, request: ApprovalWorkflowInput) -> ApprovalWorkflowOutcome:
        self._request = request
        await workflow.execute_activity(
            APPROVAL_BEGIN_ACTIVITY_NAME,
            request,
            task_queue=TASK_CONTROL_TASK_QUEUE,
            result_type=ApprovalWorkflowInput,
            schedule_to_close_timeout=timedelta(minutes=2),
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=_retry_policy(),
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
                        schedule_to_close_timeout=timedelta(minutes=2),
                        start_to_close_timeout=timedelta(seconds=20),
                        retry_policy=_retry_policy(),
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
                schedule_to_close_timeout=timedelta(minutes=2),
                start_to_close_timeout=timedelta(seconds=20),
                retry_policy=_retry_policy(),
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
            request is None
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


def _retry_policy() -> RetryPolicy:
    return RetryPolicy(
        initial_interval=timedelta(seconds=1),
        backoff_coefficient=2,
        maximum_interval=timedelta(seconds=10),
        maximum_attempts=5,
        non_retryable_error_types=[
            "GridCrewAuthorizationDenied",
            "GridCrewInvalidTaskFact",
        ],
    )
