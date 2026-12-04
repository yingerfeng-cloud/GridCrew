"""Temporal-owned Schedule occurrence wrapper for the complete Task lifetime."""

from __future__ import annotations

from datetime import timedelta

from gridcrew_contracts import (
    CheckScheduledTaskInput,
    CheckScheduledTaskResult,
    ScheduledWorkflowResult,
    ScheduleWorkflowInput,
    StartedScheduleOccurrence,
    StartScheduleOccurrenceInput,
)
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

from gridcrew_temporal_workflows.constants import (
    SCHEDULE_CHECK_TASK_ACTIVITY_NAME,
    SCHEDULE_START_OCCURRENCE_ACTIVITY_NAME,
    SCHEDULE_WORKFLOW_NAME,
    TASK_CONTROL_TASK_QUEUE,
)


@workflow.defn(name=SCHEDULE_WORKFLOW_NAME)
class ScheduledEmployeeWorkflow:
    """Hold Skip/BufferOne overlap until the real employee Task closes."""

    @workflow.run
    async def run(self, request: ScheduleWorkflowInput) -> ScheduledWorkflowResult:
        info = workflow.info()
        occurrence: StartedScheduleOccurrence = await workflow.execute_activity(
            SCHEDULE_START_OCCURRENCE_ACTIVITY_NAME,
            StartScheduleOccurrenceInput(
                schema_version=request.schema_version,
                tenant_id=request.tenant_id,
                schedule_id=request.schedule_id,
                revision=request.revision,
                workflow_id=info.workflow_id,
                run_id=info.run_id,
            ),
            task_queue=TASK_CONTROL_TASK_QUEUE,
            result_type=StartedScheduleOccurrence,
            activity_id="start-formal-occurrence" if request.schema_version == 2 else None,
            start_to_close_timeout=timedelta(seconds=90 if request.schema_version == 2 else 20),
            schedule_to_close_timeout=timedelta(minutes=5 if request.schema_version == 2 else 2),
            heartbeat_timeout=timedelta(seconds=5),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
        check = CheckScheduledTaskInput(
            tenant_id=request.tenant_id,
            schedule_id=request.schedule_id,
            occurrence_key=occurrence.occurrence_key,
            task_id=occurrence.task_id,
        )
        while True:
            try:
                status: CheckScheduledTaskResult = await workflow.execute_activity(
                    SCHEDULE_CHECK_TASK_ACTIVITY_NAME,
                    check,
                    task_queue=TASK_CONTROL_TASK_QUEUE,
                    result_type=CheckScheduledTaskResult,
                    start_to_close_timeout=timedelta(seconds=15),
                    schedule_to_close_timeout=timedelta(minutes=1),
                    heartbeat_timeout=timedelta(seconds=5),
                    retry_policy=RetryPolicy(maximum_attempts=3),
                )
            except ActivityError:
                # A temporary observation failure must not release the overlap slot.
                await workflow.sleep(timedelta(seconds=5))
                continue
            if status.status != "pending":
                return ScheduledWorkflowResult(
                    tenant_id=request.tenant_id,
                    schedule_id=request.schedule_id,
                    occurrence_key=occurrence.occurrence_key,
                    task_id=occurrence.task_id,
                    task_status=status.status,
                )
            await workflow.sleep(timedelta(seconds=5))
