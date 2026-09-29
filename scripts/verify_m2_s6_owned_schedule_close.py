"""Finish only two identified original wrappers; their failed Tasks stay failed."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from gridcrew_application import (  # noqa: E402
    AuthorizationService,
    TemporalDispatchService,
    task_workflow_id,
)
from gridcrew_contracts import ScheduledWorkflowResult, TaskWorkflowInput  # noqa: E402
from gridcrew_dispatcher.main import TemporalTaskClient  # noqa: E402
from gridcrew_persistence import (  # noqa: E402
    SqlAuthorizationReader,
    SqlSecurityAuditWriter,
    SqlTemporalDispatchStore,
)
from gridcrew_temporal_workflows import (  # noqa: E402
    DATA_CONVERTER,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
    ScheduledEmployeeWorkflow,
)
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402
from temporalio.client import Client, WorkflowExecutionStatus  # noqa: E402
from temporalio.worker import Replayer  # noqa: E402

from scripts.verify_m2_s5_existing_project import (  # noqa: E402
    PROJECT,
    existing_project_environment,
)
from tests.integration.test_m2_worker_health import ROLES, _ready, _start  # noqa: E402

# Exact read-only identified fixtures, not prefix-discovered mutation targets.
TARGETS = (
    (
        "gridcrew_test_s6_trace_e90245cb87a24c8881be488fd9486013",
        "57f0c119-3780-41cd-ae04-2337bade7104",
        "01a0e80f-c3cf-7852-a21b-43449c163fc5",
        "01a0e80f-c2ee-7b3e-8061-60944c98128c",
        "s6-trace-91f16804c7b54610804f0ef902ab59f3",
    ),
    (
        "gridcrew_test_s6_trace_ac5b5da47e73455585bffb1e0103e9ee",
        "a45dfbf4-e401-4bbd-8b20-ec9ef1dca849",
        "01a0e81b-3cc3-7a6a-aa9d-e4fb77142e06",
        "01a0e81b-3be8-721e-9e16-52c044ab69e0",
        "s6-trace-d1a65b84596343a8a89ab8f852d8788b",
    ),
)


async def observe_original(
    database: str, task_text: str, task_run: str, wrapper_run: str, namespace: str
) -> None:
    environment = existing_project_environment(PROJECT, database)
    os.environ.update(environment)
    engine = create_async_engine(environment["GRIDCREW_TEST_APP_DATABASE_URL"])
    task_id = UUID(task_text)
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SET TRANSACTION READ ONLY"))
            assert await connection.scalar(text("SELECT count(*) FROM tasks")) == 1
            assert await connection.scalar(text("SELECT count(*) FROM schedule_occurrences")) == 1
            assert await connection.scalar(text("SELECT count(*) FROM evidence")) == 0
            row = (
                await connection.execute(
                    text(
                        "SELECT t.tenant_id,c.namespace,c.workflow_id,c.first_run_id,"
                        "c.current_run_id,c.current_generation,o.workflow_id AS wrapper_id,"
                        "o.run_id AS wrapper_run,s.temporal_schedule_id FROM tasks t "
                        "JOIN workflow_execution_chains c ON c.tenant_id=t.tenant_id "
                        "AND c.task_id=t.id JOIN schedule_occurrences o "
                        "ON o.tenant_id=t.tenant_id AND o.task_id=t.id "
                        "JOIN schedule_bindings s ON s.tenant_id=o.tenant_id "
                        "AND s.id=o.schedule_id WHERE t.id=:task"
                    ),
                    {"task": task_id},
                )
            ).one()
        assert row.namespace == namespace
        assert row.first_run_id == row.current_run_id == task_run
        assert row.current_generation == 1 and row.wrapper_run == wrapper_run
        assert row.workflow_id == task_workflow_id(row.tenant_id, task_id)
        client = await Client.connect(
            environment["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
            namespace=namespace,
            data_converter=DATA_CONVERTER,
        )
        task_handle = client.get_workflow_handle(row.workflow_id, run_id=task_run)
        task_description = await task_handle.describe()
        assert task_description.status is WorkflowExecutionStatus.FAILED
        assert task_description.close_time is not None
        schedule = client.get_schedule_handle(row.temporal_schedule_id)
        assert (await schedule.describe()).schedule.state.paused
        wrapper = client.get_workflow_handle(
            row.wrapper_id, run_id=wrapper_run, result_type=ScheduledWorkflowResult
        )
        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
        )
        reconciler = TemporalDispatchService(
            authorization,
            SqlTemporalDispatchStore.from_engine(engine),
            TemporalTaskClient(client),
            environment="test",
        )
        processes = []
        async with AsyncExitStack() as stack:
            # Only the original live wrapper can observe the already FAILED
            # original Task. Never reset/start/approve/cancel a Task or Schedule.
            if (await wrapper.describe()).close_time is None:
                for role in ROLES:
                    owned = await _start(role, namespace)
                    processes.append(owned)
                    stack.push_async_callback(owned.stop)
                await asyncio.gather(*(_ready(owned) for owned in processes))
            result = await asyncio.wait_for(wrapper.result(), 30)
            assert result.task_id == task_id and result.task_status == "failed"
            assert (await wrapper.describe()).close_time is not None
            assert await reconciler.reconcile_closed() in {0, 1}
            assert (await task_handle.describe()).status is WorkflowExecutionStatus.FAILED
            assert (await schedule.describe()).schedule.state.paused
            task_history = await task_handle.fetch_history()
            # Decode actual input outside the Workflow sandbox first. This
            # validates the original scope and initializes the same converter
            # normally, rather than suppressing late-module warnings.
            decoded = (
                await DATA_CONVERTER.decode(
                    task_history.events[
                        0
                    ].workflow_execution_started_event_attributes.input.payloads,
                    [TaskWorkflowInput],
                )
            )[0]
            assert isinstance(decoded, TaskWorkflowInput)
            assert decoded.tenant_id == row.tenant_id and decoded.task_id == task_id
            replayer = Replayer(
                workflows=[
                    DigitalEmployeeTaskWorkflow,
                    HumanApprovalWorkflow,
                    ScheduledEmployeeWorkflow,
                ],
                data_converter=DATA_CONVERTER,
            )
            await replayer.replay_workflow(task_history)
            await replayer.replay_workflow(await wrapper.fetch_history())
            await asyncio.gather(*(owned.stop() for owned in processes))
            assert all(owned.process.returncode == 0 for owned in processes)
        async with engine.connect() as connection:
            await connection.execute(text("SET TRANSACTION READ ONLY"))
            assert await connection.scalar(text("SELECT count(*) FROM evidence")) == 0
            assert await connection.scalar(text("SELECT count(*) FROM tasks")) == 1
            assert (
                await connection.scalar(
                    text("SELECT close_status FROM workflow_execution_runs WHERE run_id=:run"),
                    {"run": task_run},
                )
                == "failed"
            )
        print(
            json.dumps(
                {
                    "database": database,
                    "namespace": namespace,
                    "task_id": task_text,
                    "task_run_id": task_run,
                    "task_state": "failed",
                    "original_run_preserved": True,
                    "wrapper_run_id": wrapper_run,
                    "wrapper_state": "completed",
                    "evidence_count": 0,
                    "schedule_paused": True,
                    "worker_exit_codes": [p.process.returncode for p in processes],
                }
            )
        )
    finally:
        await engine.dispose()


async def main() -> None:
    if not os.environ.get("GRIDCREW_TEST_OTLP_ENDPOINT"):
        raise RuntimeError("This owned fixture check requires its real Collector endpoint")
    for target in TARGETS:
        await observe_original(*target)


if __name__ == "__main__":
    asyncio.run(main())
