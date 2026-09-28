"""GridCrew Tool Worker entry point."""

from __future__ import annotations

import asyncio

from gridcrew_application import AuthorizationService, TaskService
from gridcrew_config import Settings, load_settings
from gridcrew_observability import configure_observability
from gridcrew_persistence import (
    DatabaseProbe,
    SqlApprovalActivityStore,
    SqlAuthorizationReader,
    SqlInputActivityStore,
    SqlScheduleStore,
    SqlSecurityAuditWriter,
    SqlTaskActivityStore,
    SqlTaskCompensationStore,
    SqlTaskLifecycleStore,
    SqlTaskStore,
    create_database_engine,
)
from gridcrew_temporal_workflows import DATA_CONVERTER, TASK_CONTROL_TASK_QUEUE, TOOL_TASK_QUEUE
from temporalio.client import Client
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.worker import Worker

from gridcrew_worker_tool.activities import ToolActivities
from gridcrew_worker_tool.approval_activities import ApprovalControlActivities
from gridcrew_worker_tool.input_activities import InputControlActivities
from gridcrew_worker_tool.schedule_activities import ScheduleControlActivities
from gridcrew_worker_tool.task_activities import TaskControlActivities
from gridcrew_worker_tool.task_lifecycle import TaskLifecycleActivities


async def run_worker(settings: Settings) -> None:
    observability = configure_observability(settings)
    engine = create_database_engine(settings)
    client = await Client.connect(
        settings.temporal_address,
        namespace=settings.temporal_namespace,
        api_key=settings.temporal_api_key.get_secret_value() if settings.temporal_api_key else None,
        tls=True if settings.temporal_api_key else False,
        data_converter=DATA_CONVERTER,
        interceptors=[TracingInterceptor(observability.tracer)],
    )
    activities = ToolActivities(DatabaseProbe(engine), settings.service_name)
    task_activities = TaskControlActivities(
        SqlTaskActivityStore.from_engine(engine), SqlTaskCompensationStore.from_engine(engine)
    )
    approval_activities = ApprovalControlActivities(SqlApprovalActivityStore.from_engine(engine))
    input_activities = InputControlActivities(SqlInputActivityStore.from_engine(engine))
    lifecycle = TaskLifecycleActivities(SqlTaskLifecycleStore.from_engine(engine), client)
    task_store = SqlTaskStore.from_engine(engine)
    schedule_activities = ScheduleControlActivities(
        SqlScheduleStore.from_engine(engine),
        task_store,
        TaskService(
            AuthorizationService(
                SqlAuthorizationReader.from_engine(engine),
                SqlSecurityAuditWriter.from_engine(engine),
            ),
            task_store,
            environment=settings.env.value,
        ),
        client,
    )
    smoke_worker = Worker(
        client,
        task_queue=TOOL_TASK_QUEUE,
        activities=[activities.probe_postgresql],
    )
    control_worker = Worker(
        client,
        task_queue=TASK_CONTROL_TASK_QUEUE,
        activities=[
            task_activities.prepare_task,
            task_activities.record_result,
            task_activities.compensate_result,
            task_activities.mark_compensation_pending,
            lifecycle.request_cancel,
            lifecycle.accept_recovery,
            lifecycle.complete_recovery,
            approval_activities.begin_approval,
            approval_activities.decide_approval,
            approval_activities.timeout_approval,
            input_activities.open_input,
            input_activities.accept_input,
            input_activities.timeout_input,
            schedule_activities.start_occurrence,
            schedule_activities.check_task,
        ],
    )
    try:
        await asyncio.gather(smoke_worker.run(), control_worker.run())
    finally:
        await engine.dispose()
        observability.shutdown()


def run() -> None:
    asyncio.run(run_worker(load_settings()))
