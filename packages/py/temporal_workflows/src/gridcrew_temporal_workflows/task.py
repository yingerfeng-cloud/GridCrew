"""Deterministic M2 digital employee task workflow."""

from __future__ import annotations

from datetime import timedelta

from gridcrew_contracts import (
    InspectTaskArtifactResult,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskWorkflowInput,
    TaskWorkflowResult,
)
from temporalio import workflow
from temporalio.common import RetryPolicy

from gridcrew_temporal_workflows.constants import (
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_INSPECT_ARTIFACT_ACTIVITY_NAME,
    TASK_PREPARE_ACTIVITY_NAME,
    TASK_RECORD_RESULT_ACTIVITY_NAME,
    TASK_WORKFLOW_NAME,
)


@workflow.defn(name=TASK_WORKFLOW_NAME)
class DigitalEmployeeTaskWorkflow:
    """Validate trusted facts, inspect real bytes, and commit a verified deliverable."""

    @workflow.run
    async def run(self, request: TaskWorkflowInput) -> TaskWorkflowResult:
        await workflow.execute_activity(
            TASK_PREPARE_ACTIVITY_NAME,
            request,
            task_queue=TASK_CONTROL_TASK_QUEUE,
            result_type=PrepareTaskActivityResult,
            schedule_to_close_timeout=timedelta(minutes=2),
            start_to_close_timeout=timedelta(seconds=20),
            heartbeat_timeout=timedelta(seconds=5),
            retry_policy=_retry_policy(),
        )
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
