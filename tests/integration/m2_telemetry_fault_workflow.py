"""Actual SDK faults on an owned infrastructure queue, not business Tasks."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import cast

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError


@workflow.defn(name="GridCrewS6OwnedTelemetryFaultWorkflow")
class TelemetryFaultWorkflow:
    def __init__(self) -> None:
        self.finished = False
        self.marker = ""
        self.mode = ""

    @workflow.run
    async def run(self, mode: str, marker: str) -> int:
        self.marker = marker
        self.mode = mode
        if mode == "workflow_failure":
            raise ApplicationError(marker, type="OwnedSyntheticFault", non_retryable=True)
        if mode in {"query_failure", "update_failure", "update_rejected"}:
            await workflow.wait_condition(lambda: self.finished)
            return 0
        return cast(
            int,
            await workflow.execute_activity(
                "GridCrewS6OwnedTelemetryFaultActivity",
                args=[mode, marker],
                result_type=int,
                start_to_close_timeout=timedelta(seconds=2),
                schedule_to_close_timeout=timedelta(seconds=20),
                heartbeat_timeout=timedelta(seconds=1),
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(milliseconds=100),
                    maximum_interval=timedelta(milliseconds=100),
                    maximum_attempts=3 if mode == "retry" else 1,
                ),
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            ),
        )

    @workflow.query(name="query")
    def query(self) -> str:
        raise ApplicationError(self.marker, type="OwnedSyntheticFault", non_retryable=True)

    @workflow.update(name="decide")
    async def decide(self) -> int:
        raise ApplicationError(self.marker, type="OwnedSyntheticFault", non_retryable=True)

    @decide.validator
    def validate_decide(self) -> None:
        if self.mode == "update_rejected":
            raise ApplicationError(self.marker, type="OwnedSyntheticFault", non_retryable=True)

    @workflow.signal(name="finish")
    def finish(self) -> None:
        self.finished = True


@activity.defn(name="GridCrewS6OwnedTelemetryFaultActivity")
async def telemetry_fault_activity(mode: str, marker: str) -> int:
    attempt = activity.info().attempt
    if mode == "retry":
        if attempt < 3:
            raise RuntimeError(marker)
        return attempt
    if mode == "activity_failure":
        raise ApplicationError(marker, type="OwnedSyntheticFault", non_retryable=True)
    # Real timeout/cancellation, not a synthesized History/SDK error object.
    while True:
        activity.heartbeat("owned-infrastructure-probe")
        await asyncio.sleep(0.1)
