"""Actual continuation Activity/SDK error boundary with explicit History and SQL ports."""

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    import asyncio
    from datetime import timedelta
    from pathlib import Path
    from types import SimpleNamespace
    from typing import Any, cast
    from uuid import uuid4

    import pytest
    from gridcrew_contracts.execution import TaskWorkflowInput
    from gridcrew_persistence import SqlTemporalDispatchStore
    from gridcrew_temporal_workflows import DATA_CONVERTER
    from gridcrew_temporal_workflows.constants import (
        TASK_CONTROL_TASK_QUEUE,
        TASK_REGISTER_RUN_ACTIVITY_NAME,
    )
    from gridcrew_worker_tool.task_runs import TaskRunActivities
    from temporalio import activity
    from temporalio.client import Client, WorkflowFailureError
    from temporalio.common import RetryPolicy
    from temporalio.exceptions import ApplicationError
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, Worker

    from tests.test_m3_run_registration_host import request

SERVER = str(Path(".tools/temporal-test-server/temporal-test-server-sdk-python-1.30.0").absolute())
PRIVATE = "synthetic-private-native-run-registration-error"


@workflow.defn(name="M3RunRegistrationFailureProbe")
class RegistrationProbe:
    @workflow.run
    async def run(self, value: TaskWorkflowInput) -> None:
        await workflow.execute_activity(
            TASK_REGISTER_RUN_ACTIVITY_NAME,
            value,
            task_queue=TASK_CONTROL_TASK_QUEUE,
            start_to_close_timeout=timedelta(seconds=5),
            schedule_to_close_timeout=timedelta(seconds=30),
            heartbeat_timeout=timedelta(seconds=1),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(milliseconds=10),
                maximum_interval=timedelta(milliseconds=10),
                maximum_attempts=3,
            ),
        )


@pytest.mark.parametrize("phase", ["parent", "current"])
@pytest.mark.parametrize("permanent", [False, True])
async def test_real_activity_history_omits_original_error_and_preserves_retry_and_replay(
    phase: str, permanent: bool, tmp_path: Path
) -> None:
    attempts: list[int] = []
    started = asyncio.Event()
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER, test_server_existing_path=SERVER
    ) as env:

        class Port:
            namespace = env.client.namespace

            def get_workflow_handle(self, _: str, *, run_id: str) -> Any:
                current = "parent" if run_id == "synthetic-parent" else "current"

                async def fetch(**__: Any) -> object:
                    if current == phase:
                        started.set()
                        attempts.append(activity.info().attempt)
                        if permanent:
                            raise ApplicationError(
                                PRIVATE, {"private": PRIVATE}, type=PRIVATE, non_retryable=True
                            )
                        raise RuntimeError(PRIVATE)
                    return object()

                return SimpleNamespace(fetch_history=fetch)

            async def record_continuation(self, *_: Any, **__: Any) -> None:
                raise AssertionError("SQL port must not be reached after History source failure")

        port = Port()
        handlers = TaskRunActivities(cast(SqlTemporalDispatchStore, port), cast(Client, port))
        queue = "synthetic-registration-workflow-" + uuid4().hex
        async with (
            Worker(env.client, task_queue=queue, workflows=[RegistrationProbe]),
            Worker(
                env.client,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activities=[handlers.register_continued_run],
            ),
        ):
            handle = await env.client.start_workflow(
                RegistrationProbe.run,
                request(),
                id="registration-boundary-" + uuid4().hex,
                task_queue=queue,
            )
            # Enable time skipping only after a real Activity has been polled;
            # otherwise an idle test server can jump before the Worker starts.
            await asyncio.wait_for(started.wait(), timeout=10)
            # This SDK test handle unlocks the clock in result(); nesting the
            # private unlock context can underflow the test-server lock count.
            with pytest.raises(WorkflowFailureError) as terminal:
                await asyncio.wait_for(handle.result(), timeout=45)
            history = await handle.fetch_history()
            assert attempts == ([1] if permanent else [1, 2, 3]), str(terminal.value.cause)
            failures = [
                e.activity_task_failed_event_attributes.failure
                for e in history.events
                if e.HasField("activity_task_failed_event_attributes")
            ]
            assert len(failures) == 1
            failure = failures[0]
            assert failure.application_failure_info.type == "GridCrewTaskControlUnavailable"
            assert failure.application_failure_info.non_retryable is permanent
            assert (
                not failure.HasField("cause")
                and not failure.application_failure_info.details.payloads
            )
            raw = tuple(e.SerializeToString(deterministic=True) for e in history.events)
            assert all(PRIVATE.encode() not in value for value in raw)
            (tmp_path / f"registration-failure-{phase}-{permanent}.json").write_text(
                history.to_json()
            )
            before = attempts[:]
            await Replayer(
                workflows=[RegistrationProbe], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            assert attempts == before and raw == tuple(
                e.SerializeToString(deterministic=True) for e in history.events
            )
