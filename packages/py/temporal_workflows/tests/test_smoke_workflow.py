from __future__ import annotations

from contextlib import AsyncExitStack
from pathlib import Path

import pytest
from gridcrew_contracts import (
    ArtifactProbeInput,
    ArtifactProbeResult,
    SmokeWorkflowInput,
    SmokeWorkflowResult,
    ToolProbeInput,
    ToolProbeResult,
)
from gridcrew_temporal_workflows import (
    AGENT_TASK_QUEUE,
    ARTIFACT_ACTIVITY_NAME,
    ARTIFACT_TASK_QUEUE,
    DATA_CONVERTER,
    TOOL_ACTIVITY_NAME,
    TOOL_TASK_QUEUE,
    GridCrewPlatformSmokeWorkflow,
)
from temporalio import activity
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowHandle
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

attempts: list[int] = []


@pytest.fixture(scope="session")
def temporal_test_server_cache() -> str:
    cache_directory = Path(".tools/temporal-test-server").resolve()
    cache_directory.mkdir(parents=True, exist_ok=True)
    return str(cache_directory)


@activity.defn(name=TOOL_ACTIVITY_NAME)
async def retrying_tool_probe(request: ToolProbeInput) -> ToolProbeResult:
    attempt = activity.info().attempt
    attempts.append(attempt)
    activity.heartbeat({"attempt": attempt})
    if attempt <= request.fail_attempts:
        raise ApplicationError(
            "test retry",
            type="GridCrewRetryableProbeError",
            non_retryable=False,
        )
    return ToolProbeResult(
        attempt=attempt,
        database_status="ok",
        worker_service_name="test-tool-worker",
        correlation_id=request.correlation_id,
        trace_id=request.trace_id,
    )


@activity.defn(name=ARTIFACT_ACTIVITY_NAME)
async def successful_artifact_probe(request: ArtifactProbeInput) -> ArtifactProbeResult:
    activity.heartbeat({"phase": "test"})
    return ArtifactProbeResult(
        object_store_status="ok",
        checksum_verified=True,
        checksum_sha256="a" * 64,
        object_key=f"system/smoke/{request.request_id}/payload.json",
        worker_service_name="test-artifact-worker",
        correlation_id=request.correlation_id,
        trace_id=request.trace_id,
    )


@pytest.mark.asyncio
async def test_smoke_workflow_retries_across_worker_queues_and_replays(
    temporal_test_server_cache: str,
) -> None:
    attempts.clear()
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER,
        download_dest_dir=temporal_test_server_cache,
    ) as environment:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(
                Worker(
                    environment.client,
                    task_queue=AGENT_TASK_QUEUE,
                    workflows=[GridCrewPlatformSmokeWorkflow],
                )
            )
            await stack.enter_async_context(
                Worker(
                    environment.client,
                    task_queue=TOOL_TASK_QUEUE,
                    activities=[retrying_tool_probe],
                )
            )
            await stack.enter_async_context(
                Worker(
                    environment.client,
                    task_queue=ARTIFACT_TASK_QUEUE,
                    activities=[successful_artifact_probe],
                )
            )
            handle: WorkflowHandle[
                GridCrewPlatformSmokeWorkflow, SmokeWorkflowResult
            ] = await environment.client.start_workflow(
                GridCrewPlatformSmokeWorkflow.run,
                SmokeWorkflowInput(
                    request_id="test-request",
                    correlation_id="test-correlation",
                    trace_id="test-trace",
                    environment="test",
                    fail_tool_attempts=2,
                ),
                id="gridcrew-smoke-test-request",
                task_queue=AGENT_TASK_QUEUE,
            )
            result = await handle.result()
            history = await handle.fetch_history()

    started_activity_events = [
        event
        for event in history.events
        if event.event_type == EventType.Value("EVENT_TYPE_ACTIVITY_TASK_STARTED")
    ]
    assert attempts == [1, 2, 3]
    assert started_activity_events[0].activity_task_started_event_attributes.attempt == 3
    assert result.workflow_id == "gridcrew-smoke-test-request"
    assert result.tool_activity_attempt == 3
    assert result.database_status == "ok"
    assert result.object_store_status == "ok"
    assert result.checksum_verified is True
    assert result.completed_at >= result.started_at

    await Replayer(
        workflows=[GridCrewPlatformSmokeWorkflow],
        data_converter=DATA_CONVERTER,
    ).replay_workflow(history)
