"""The original Temporal kernel waits for all case parents and collects one result."""

from datetime import timedelta

from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_CLOSE,
    EVALUATION_OBSERVE,
    EVALUATION_QUEUE,
    EVALUATION_SAVE,
    EVALUATION_WORKFLOW,
    LEGACY_SCORE_ATTEMPT_SECONDS,
    SCORE_ATTEMPT_SECONDS,
    SCORE_SCHEDULE_SECONDS,
    EvaluationWorkflowClosing,
    EvaluationWorkflowProgress,
    EvaluationWorkflowReference,
    EvaluationWorkflowResult,
)
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=30),
    maximum_attempts=3,
)


@workflow.defn(name=EVALUATION_WORKFLOW)
class EvaluationWorkflow:
    @workflow.run
    async def run(self, reference: EvaluationWorkflowReference) -> EvaluationWorkflowResult:
        for _ in range(256):
            progress = await workflow.execute_activity(
                EVALUATION_OBSERVE,
                reference,
                task_queue=EVALUATION_QUEUE,
                result_type=EvaluationWorkflowProgress,
                start_to_close_timeout=timedelta(seconds=720),
                schedule_to_close_timeout=timedelta(seconds=2400),
                heartbeat_timeout=timedelta(seconds=30),
                retry_policy=RETRY,
            )
            if progress.reference != reference:
                raise ApplicationError("Evaluation progress has another source", non_retryable=True)
            if progress.all_parents_closed:
                break
            await workflow.sleep(timedelta(seconds=30))
        else:
            # Only the native kernel decides when to wait/continue. Stable source and
            # result identities survive Run changes; no database scheduler is involved.
            workflow.continue_as_new(reference)
        closing = await workflow.execute_activity(
            EVALUATION_CLOSE,
            reference,
            task_queue=EVALUATION_QUEUE,
            result_type=EvaluationWorkflowClosing,
            start_to_close_timeout=timedelta(seconds=1560),
            schedule_to_close_timeout=timedelta(seconds=4800),
            heartbeat_timeout=timedelta(seconds=30),
            retry_policy=RETRY,
        )
        if closing.reference != reference:
            raise ApplicationError("Evaluation closing has another source", non_retryable=True)
        result: EvaluationWorkflowResult = await workflow.execute_activity(
            EVALUATION_SAVE,
            closing,
            task_queue=EVALUATION_QUEUE,
            result_type=EvaluationWorkflowResult,
            start_to_close_timeout=timedelta(
                seconds=SCORE_ATTEMPT_SECONDS
                if workflow.patched("m3-evaluation-cold-score-window-v1")
                else LEGACY_SCORE_ATTEMPT_SECONDS
            ),
            schedule_to_close_timeout=timedelta(seconds=SCORE_SCHEDULE_SECONDS),
            heartbeat_timeout=timedelta(seconds=30),
            retry_policy=RETRY,
        )
        if (
            result.reference != reference
            or result.journal_collection_id != closing.journal_collection_id
        ):
            raise ApplicationError("Evaluation result has another source", non_retryable=True)
        return result
