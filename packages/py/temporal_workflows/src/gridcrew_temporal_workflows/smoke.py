"""M0-only deterministic platform smoke workflow."""

from __future__ import annotations

from datetime import timedelta

from gridcrew_contracts import (
    ArtifactProbeInput,
    ArtifactProbeResult,
    SmokeWorkflowInput,
    SmokeWorkflowResult,
    ToolProbeInput,
    ToolProbeResult,
)
from temporalio import workflow
from temporalio.common import RetryPolicy

from gridcrew_temporal_workflows.constants import (
    ARTIFACT_ACTIVITY_NAME,
    ARTIFACT_TASK_QUEUE,
    SMOKE_WORKFLOW_NAME,
    TOOL_ACTIVITY_NAME,
    TOOL_TASK_QUEUE,
)


@workflow.defn(name=SMOKE_WORKFLOW_NAME)
class GridCrewPlatformSmokeWorkflow:
    """Prove Temporal orchestration across independently deployed workers."""

    @workflow.run
    async def run(self, request: SmokeWorkflowInput) -> SmokeWorkflowResult:
        started_at = workflow.now()
        tool_result = await workflow.execute_activity(
            TOOL_ACTIVITY_NAME,
            ToolProbeInput(
                request_id=request.request_id,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
                fail_attempts=request.fail_tool_attempts,
            ),
            task_queue=TOOL_TASK_QUEUE,
            result_type=ToolProbeResult,
            schedule_to_close_timeout=timedelta(minutes=1),
            start_to_close_timeout=timedelta(seconds=10),
            heartbeat_timeout=timedelta(seconds=5),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(seconds=1),
                backoff_coefficient=2,
                maximum_interval=timedelta(seconds=4),
                maximum_attempts=6,
                non_retryable_error_types=["GridCrewProbeInputError"],
            ),
        )
        artifact_result = await workflow.execute_activity(
            ARTIFACT_ACTIVITY_NAME,
            ArtifactProbeInput(
                request_id=request.request_id,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
                environment=request.environment,
            ),
            task_queue=ARTIFACT_TASK_QUEUE,
            result_type=ArtifactProbeResult,
            schedule_to_close_timeout=timedelta(minutes=1),
            start_to_close_timeout=timedelta(seconds=20),
            heartbeat_timeout=timedelta(seconds=5),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(seconds=1),
                backoff_coefficient=2,
                maximum_interval=timedelta(seconds=4),
                maximum_attempts=4,
                non_retryable_error_types=["GridCrewChecksumMismatch", "GridCrewProbeInputError"],
            ),
        )
        info = workflow.info()
        return SmokeWorkflowResult(
            workflow_id=info.workflow_id,
            run_id=info.run_id,
            request_id=request.request_id,
            tool_activity_attempt=tool_result.attempt,
            database_status=tool_result.database_status,
            object_store_status=artifact_result.object_store_status,
            checksum_verified=artifact_result.checksum_verified,
            correlation_id=request.correlation_id,
            trace_id=request.trace_id,
            started_at=started_at,
            completed_at=workflow.now(),
        )
