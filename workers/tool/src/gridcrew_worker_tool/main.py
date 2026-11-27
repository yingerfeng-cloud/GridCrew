"""GridCrew Tool Worker entry point."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from gridcrew_application.evaluation_privacy_operations import installed_m1_capture
from gridcrew_config import Settings, load_settings
from gridcrew_config.worker_collectors import load_worker_collectors
from gridcrew_observability import configure_observability
from gridcrew_observability.activity import ActivityTelemetry
from gridcrew_observability.database import observe_sql_execution
from gridcrew_observability.privacy_task_starts import task_start_plugins
from gridcrew_observability.privacy_temporal import business_activity_interceptors
from gridcrew_observability.worker_lifecycle import (
    WorkerHealth,
    WorkerHealthServer,
    run_owned_workers,
)
from gridcrew_persistence import (
    DatabaseProbe,
    SqlApprovalActivityStore,
    SqlInputActivityStore,
    SqlTaskLifecycleStore,
    SqlTemporalDispatchStore,
    create_database_engine,
)
from gridcrew_persistence.decision_reading import decision_collector, decision_uses_observed_usage
from gridcrew_persistence.worker_collectors import verify_worker_collectors
from gridcrew_temporal_workflows import DATA_CONVERTER, TASK_CONTROL_TASK_QUEUE, TOOL_TASK_QUEUE
from gridcrew_temporal_workflows.activity_observation import ActivityObservationInterceptor
from gridcrew_temporal_workflows.constants import TASK_TOOL_TASK_QUEUE
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from gridcrew_temporal_workflows.tracing import GridCrewTracingInterceptor
from gridcrew_temporal_workflows.worker_health import probe_owned_pollers
from gridcrew_temporal_workflows.worker_profiles import runtime_worker_identity
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.client import Client
from temporalio.worker import Worker

from gridcrew_worker_tool.activities import ToolActivities
from gridcrew_worker_tool.approval_activities import ApprovalControlActivities
from gridcrew_worker_tool.capability_factory import CapabilityBindings, capability_activities
from gridcrew_worker_tool.factory import schedule_control_activities, task_control_activities
from gridcrew_worker_tool.input_activities import InputControlActivities
from gridcrew_worker_tool.startup import load_capability_bindings
from gridcrew_worker_tool.task_lifecycle import TaskLifecycleActivities
from gridcrew_worker_tool.task_runs import TaskRunActivities


async def run_worker(settings: Settings, *, bindings: CapabilityBindings | None = None) -> None:
    if settings.runtime_profile == "m3" and bindings is None:
        raise ValueError("M3 Tool Worker requires explicit capability bindings")
    manifest = (
        load_worker_collectors(settings.worker_collectors_path)
        if settings.runtime_profile == "m3"
        else None
    )
    observability = configure_observability(settings)
    engine = None
    try:
        engine = create_database_engine(settings, observer=observe_sql_execution)
        if manifest is not None:
            assert bindings is not None
            await verify_worker_collectors(
                engine,
                manifest,
                {"model": decision_collector(bindings.decisions), "capability": bindings.collector},
            )
        client = await Client.connect(
            settings.temporal_address,
            plugins=task_start_plugins(),
            runtime=safe_temporal_runtime(),
            namespace=settings.temporal_namespace,
            identity=runtime_worker_identity(
                settings.runtime_profile,
                "tool",
                usage_based=bindings is not None
                and decision_uses_observed_usage(bindings.decisions),
            ),
            api_key=settings.temporal_api_key.get_secret_value()
            if settings.temporal_api_key
            else None,
            tls=True if settings.temporal_api_key else False,
            data_converter=DATA_CONVERTER,
            interceptors=[GridCrewTracingInterceptor(observability.tracer)],
        )
        owned_capture = installed_m1_capture()
        if owned_capture is not None:
            owned_capture.runtime_client_identity(client.identity, client.namespace)
        database_probe = DatabaseProbe(engine)
        activities = ToolActivities(database_probe, settings.service_name)
        observation = ActivityObservationInterceptor(
            ActivityTelemetry(observability.tracer, observability.meter)
        )
        task_activities = task_control_activities(settings, engine, client)
        capability = capability_activities(settings, engine, client, bindings) if bindings else None
        approval_activities = ApprovalControlActivities(
            SqlApprovalActivityStore.from_engine(
                engine,
                agent_subjects=capability.approval_subjects if capability else None,
                authorizations=capability.approval_authorizations if capability else None,
            )
        )
        input_activities = InputControlActivities(
            SqlInputActivityStore.from_engine(
                engine, input_values=capability.input_values if capability else None
            )
        )
        lifecycle = TaskLifecycleActivities(SqlTaskLifecycleStore.from_engine(engine), client)
        task_runs = TaskRunActivities(SqlTemporalDispatchStore.from_engine(engine), client)
        schedule_activities = schedule_control_activities(settings, engine, client)
        smoke_worker = Worker(
            client,
            task_queue=TOOL_TASK_QUEUE,
            activities=[activities.probe_postgresql],
            interceptors=[observation],
            max_concurrent_activities=settings.worker_max_activities,
            max_concurrent_activity_task_polls=min(2, settings.worker_max_activities),
            graceful_shutdown_timeout=timedelta(seconds=20),
        )
        agent_controls: list[Callable[..., Any]] = []
        if task_activities.agent is not None:
            agent_controls.extend(
                [
                    task_activities.agent.record_result,
                    task_activities.agent.compensate_result,
                    task_activities.agent.mark_pending,
                    task_activities.agent.reject_legacy_delivery,
                ]
            )
        if capability is not None:
            if capability.approval_opening is not None:
                agent_controls.append(capability.approval_opening.prepare_approval)
            if capability.review_inputs is not None:
                agent_controls.append(capability.review_inputs.review_input)
            if capability.approval_escalation is not None:
                agent_controls.append(capability.approval_escalation.prepare_escalation)
            agent_controls.extend(
                [
                    capability.plans.load_plan,
                    capability.input_opening.open_input,
                    capability.capabilities.reject_legacy_step,
                ]
            )
        control_worker = Worker(
            client,
            task_queue=TASK_CONTROL_TASK_QUEUE,
            activities=[
                task_activities.prepare_task,
                task_activities.resume_agent_input,
                task_activities.checkpoint_agent,
                task_activities.restore_agent,
                task_activities.record_result,
                task_activities.compensate_result,
                task_activities.mark_compensation_pending,
                lifecycle.request_cancel,
                lifecycle.accept_recovery,
                lifecycle.complete_recovery,
                task_runs.register_continued_run,
                approval_activities.begin_approval,
                approval_activities.decide_approval,
                approval_activities.timeout_approval,
                input_activities.open_input,
                input_activities.accept_input,
                input_activities.timeout_input,
                schedule_activities.start_occurrence,
                schedule_activities.check_task,
                *agent_controls,
            ],
            interceptors=business_activity_interceptors(observation),
            max_concurrent_activities=settings.worker_max_activities,
            max_concurrent_activity_task_polls=min(2, settings.worker_max_activities),
            graceful_shutdown_timeout=timedelta(seconds=20),
        )
        workers = [smoke_worker, control_worker]
        pollers = [
            (TOOL_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
            (TASK_CONTROL_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
        ]
        if capability is not None:
            tool_calls: list[Callable[..., Any]] = [capability.capabilities.execute_step]
            if capability.publication_previews is not None:
                tool_calls.append(capability.publication_previews.preview)
            workers.append(
                Worker(
                    client,
                    task_queue=TASK_TOOL_TASK_QUEUE,
                    activities=tool_calls,
                    interceptors=business_activity_interceptors(observation),
                    max_concurrent_activities=min(4, settings.worker_max_activities),
                    max_concurrent_activity_task_polls=min(2, settings.worker_max_activities),
                    graceful_shutdown_timeout=timedelta(seconds=20),
                )
            )
            pollers.append((TASK_TOOL_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY))
        health = WorkerHealth(freshness_seconds=settings.worker_health_probe_interval_seconds + 7)
        health.register_metrics(observability.meter, "tool")

        async def probe() -> bool:
            return (await database_probe.check()).available and await probe_owned_pollers(
                client,
                pollers,
            )

        await run_owned_workers(
            workers,
            health_server=WorkerHealthServer(health, settings.worker_health_port),
            probe=probe,
            probe_interval_seconds=settings.worker_health_probe_interval_seconds,
        )
    finally:
        try:
            if engine is not None:
                await engine.dispose()
        finally:
            observability.shutdown()


async def run_configured_worker(settings: Settings) -> None:
    if settings.runtime_profile == "core":
        await run_worker(settings)
        return
    bindings = await load_capability_bindings(settings)
    await run_worker(settings, bindings=bindings)


def run() -> None:
    asyncio.run(run_configured_worker(load_settings()))
