"""Actual generic control adapters/SDK failures, with an explicit failing SQL port."""

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    import asyncio
    from datetime import timedelta
    from pathlib import Path
    from typing import Any, cast
    from unittest.mock import Mock
    from uuid import UUID, uuid4

    import pytest
    from gridcrew_contracts.execution import MarkTaskCompensationPendingInput, TaskWorkflowInput
    from gridcrew_persistence.task_compensation import SqlTaskCompensationStore
    from gridcrew_temporal_workflows import DATA_CONVERTER
    from gridcrew_temporal_workflows.constants import (
        TASK_COMPENSATE_ACTIVITY_NAME,
        TASK_COMPENSATION_PENDING_ACTIVITY_NAME,
        TASK_CONTROL_TASK_QUEUE,
    )
    from gridcrew_worker_tool.task_activities import TaskControlActivities
    from temporalio import activity
    from temporalio.client import WorkflowFailureError
    from temporalio.common import RetryPolicy
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, Worker

SERVER = str(Path(".tools/temporal-test-server/temporal-test-server-sdk-python-1.30.0").absolute())
PRIVATE = "synthetic-private-generic-control-error"


@workflow.defn(name="M3GenericControlFailureProbe")
class GenericControlProbe:
    @workflow.run
    async def run(self, pending: bool) -> None:
        request = TaskWorkflowInput(
            tenant_id=UUID(int=1),
            task_id=UUID(int=2),
            correlation_id="synthetic",
            trace_id="a" * 32,
        )
        payload = (
            MarkTaskCompensationPendingInput(
                request=request, failure_code="compensation_activity_failed"
            )
            if pending
            else request
        )
        await workflow.execute_activity(
            TASK_COMPENSATION_PENDING_ACTIVITY_NAME if pending else TASK_COMPENSATE_ACTIVITY_NAME,
            payload,
            task_queue=TASK_CONTROL_TASK_QUEUE,
            start_to_close_timeout=timedelta(seconds=15),
            schedule_to_close_timeout=timedelta(seconds=60),
            heartbeat_timeout=timedelta(seconds=5),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(milliseconds=10),
                maximum_interval=timedelta(milliseconds=10),
                maximum_attempts=3,
            ),
        )


@pytest.mark.parametrize("pending", [False, True])
async def test_actual_control_failure_has_no_private_cause_and_replays_without_another_call(
    pending: bool, tmp_path: Path
) -> None:
    attempts: list[int] = []
    started = asyncio.Event()

    class Port:
        async def fail(self, *_: Any, **kwargs: Any) -> None:
            assert kwargs["native_activity_id"] == activity.info().activity_id
            attempts.append(activity.info().attempt)
            started.set()
            raise RuntimeError(PRIVATE)

        compensate_inspection = fail
        mark_pending = fail

    handlers = TaskControlActivities(Mock(), cast(SqlTaskCompensationStore, Port()))
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER, test_server_existing_path=SERVER
    ) as env:
        queue = "control-failure-probe-" + uuid4().hex
        async with (
            Worker(env.client, task_queue=queue, workflows=[GenericControlProbe]),
            Worker(
                env.client,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activities=[handlers.compensate_result, handlers.mark_compensation_pending],
            ),
        ):
            handle = await env.client.start_workflow(
                GenericControlProbe.run,
                pending,
                id="control-failure-" + uuid4().hex,
                task_queue=queue,
            )
            await asyncio.wait_for(started.wait(), timeout=10)
            # start_workflow returns the SDK test handle, whose result already
            # unlocks the clock. A second unlock can underflow the server lock.
            with pytest.raises(WorkflowFailureError):
                await asyncio.wait_for(handle.result(), timeout=45)
            history = await handle.fetch_history()
            assert attempts == [1, 2, 3]
            failures = [
                e.activity_task_failed_event_attributes.failure
                for e in history.events
                if e.HasField("activity_task_failed_event_attributes")
            ]
            assert len(failures) == 1 and not failures[0].HasField("cause")
            assert failures[0].application_failure_info.type == "GridCrewTaskControlUnavailable"
            raw = tuple(e.SerializeToString(deterministic=True) for e in history.events)
            assert all(PRIVATE.encode() not in entry for entry in raw)
            (tmp_path / f"generic-control-failure-{pending}.json").write_text(history.to_json())
            await Replayer(
                workflows=[GenericControlProbe], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            assert attempts == [1, 2, 3] and raw == tuple(
                e.SerializeToString(deterministic=True) for e in history.events
            )
