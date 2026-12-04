"""Bounded native SDK lifecycle probes, not GridCrew business Task fixtures."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import cast

from temporalio import activity, workflow
from temporalio.common import RetryPolicy


@workflow.defn(name="GridCrewS6OwnedDrainProbe")
class OwnedDrainWorkflow:
    @workflow.run
    async def run(self) -> str:
        return cast(
            str,
            await workflow.execute_activity(
                "GridCrewS6OwnedDrainActivity",
                result_type=str,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=1),
            ),
        )


class OwnedDrainActivity:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.completed = False

    @activity.defn(name="GridCrewS6OwnedDrainActivity")
    async def run(self) -> str:
        self.started.set()
        await self.release.wait()
        self.completed = True
        return "owned-native-activity-drained"


@workflow.defn(name="GridCrewS6OwnedExecutorFatalProbe")
class OwnedExecutorFatalWorkflow:
    @workflow.run
    async def run(self) -> str:
        return cast(
            str,
            await workflow.execute_activity(
                "GridCrewS6OwnedBrokenExecutorActivity",
                result_type=str,
                start_to_close_timeout=timedelta(seconds=10),
                retry_policy=RetryPolicy(maximum_attempts=1),
            ),
        )
