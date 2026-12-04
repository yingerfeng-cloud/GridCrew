"""S0 capability probes for the locked Temporal Python SDK.

These workflows are deliberately technical probes, not M2 business implementations.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest
from temporalio import workflow
from temporalio.client import (
    Client,
    SchedulePolicy,
    WorkflowHandle,
)
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

CAPABILITY_TASK_QUEUE = "gridcrew.m2.s0.capability"


@pytest.fixture(scope="session")
def temporal_test_server_cache() -> str:
    cache_directory = Path(".tools/temporal-test-server").resolve()
    cache_directory.mkdir(parents=True, exist_ok=True)
    return str(cache_directory)


@dataclass(frozen=True)
class CapabilityState:
    accepted: tuple[str, ...]
    signalled: bool


@workflow.defn(name="GridCrewM2S0CapabilityWorkflow")
class CapabilityWorkflow:
    def __init__(self) -> None:
        self._accepted: list[str] = []
        self._signalled = False

    @workflow.run
    async def run(self) -> CapabilityState:
        await workflow.wait_condition(lambda: self._signalled)
        return CapabilityState(tuple(self._accepted), self._signalled)

    @workflow.update(name="append_value")
    def append_value(self, value: str) -> int:
        self._accepted.append(value)
        return len(self._accepted)

    @append_value.validator
    def validate_append_value(self, value: str) -> None:
        if not value.strip():
            raise ValueError("value must not be blank")

    @workflow.signal(name="finish")
    def finish(self) -> None:
        self._signalled = True

    @workflow.query(name="state")
    def state(self) -> CapabilityState:
        return CapabilityState(tuple(self._accepted), self._signalled)


@workflow.defn(name="GridCrewM2S0ContinueAsNewWorkflow")
class ContinueAsNewWorkflow:
    @workflow.run
    async def run(self, generation: int) -> int:
        if generation < 2:
            workflow.continue_as_new(generation + 1)
        return generation


def test_locked_sdk_surface_supports_m2_primitives() -> None:
    worker_parameters = inspect.signature(Worker).parameters

    assert hasattr(workflow, "signal")
    assert hasattr(workflow, "update")
    assert hasattr(workflow, "query")
    assert hasattr(workflow, "continue_as_new")
    assert hasattr(Client, "create_schedule")
    assert hasattr(WorkflowHandle, "execute_update")
    assert hasattr(WorkflowHandle, "start_update")
    assert hasattr(WorkflowEnvironment, "start_time_skipping")
    assert hasattr(Replayer, "replay_workflow")
    assert "build_id" in worker_parameters
    assert "use_worker_versioning" in worker_parameters
    assert "deployment_config" in worker_parameters
    assert SchedulePolicy().catchup_window == timedelta(days=365)


@pytest.mark.asyncio
async def test_locked_sdk_executes_messages_continue_as_new_and_replay(
    temporal_test_server_cache: str,
) -> None:
    async with await WorkflowEnvironment.start_time_skipping(
        download_dest_dir=temporal_test_server_cache,
    ) as environment:
        async with Worker(
            environment.client,
            task_queue=CAPABILITY_TASK_QUEUE,
            workflows=[CapabilityWorkflow, ContinueAsNewWorkflow],
            build_id="gridcrew-m2-s0",
        ):
            handle = await environment.client.start_workflow(
                CapabilityWorkflow.run,
                id="gridcrew-m2-s0-message-capability",
                task_queue=CAPABILITY_TASK_QUEUE,
            )
            assert await handle.execute_update(CapabilityWorkflow.append_value, "accepted") == 1
            assert await handle.query(CapabilityWorkflow.state) == CapabilityState(
                ("accepted",), False
            )
            await handle.signal(CapabilityWorkflow.finish)
            assert await handle.result() == CapabilityState(("accepted",), True)

            history = await handle.fetch_history()
            await Replayer(workflows=[CapabilityWorkflow]).replay_workflow(history)

            continue_handle = await environment.client.start_workflow(
                ContinueAsNewWorkflow.run,
                0,
                id="gridcrew-m2-s0-continue-as-new-capability",
                task_queue=CAPABILITY_TASK_QUEUE,
            )
            assert await continue_handle.result() == 2
