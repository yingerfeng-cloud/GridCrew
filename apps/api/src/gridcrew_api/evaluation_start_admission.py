"""Read actual infrastructure and enabled cognition inventory identities; no model I/O."""

import asyncio
from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from gridcrew_application.evaluation_privacy_operations import installed_m1_capture
from gridcrew_application.evaluation_runs import EvaluationRunSource, EvaluationRunUnavailable
from gridcrew_config import Settings
from gridcrew_contracts import DependencyName, DependencyStatus, ServiceStatus
from gridcrew_contracts.model_first_business import FirstBusinessApproval
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from gridcrew_persistence.evaluation_start_admission import require_evaluation_model_funds
from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
from gridcrew_temporal_workflows.worker_health import has_recent_native_poller
from gridcrew_temporal_workflows.worker_profiles import (
    WorkerRole,
    profiled_worker_instance,
    required_worker_queues,
)
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest, DescribeTaskQueueResponse
from temporalio.client import Client

from gridcrew_api.runtime_profile import uses_observed_usage


class EvaluationStartRuntime(Protocol):
    settings: Settings
    temporal_client: Client | None

    async def dependencies(self) -> Sequence[DependencyStatus]: ...


async def require_evaluation_dispatch(
    runtime: EvaluationStartRuntime, session: AsyncSession, source: EvaluationRunSource
) -> None:
    await _require_evaluation_dispatch(
        runtime, session, source, usage_based=uses_observed_usage(runtime)
    )


async def _require_evaluation_dispatch(
    runtime: EvaluationStartRuntime,
    session: AsyncSession,
    source: EvaluationRunSource,
    *,
    usage_based: bool = False,
) -> None:
    if runtime.settings.runtime_profile != "m3":
        raise EvaluationRunUnavailable("Evaluation dispatch requires the complete M3 runtime")
    if (
        source.suite.snapshot.rules.uses_observed_usage != usage_based
        or source.suite.snapshot.model_settings.uses_observed_usage != usage_based
    ):
        raise EvaluationRunUnavailable("Evaluation model, scoring and deployment profiles differ")
    required = {
        DependencyName.POSTGRESQL,
        DependencyName.TEMPORAL,
        DependencyName.S3,
        DependencyName.WORKER_AGENT,
        DependencyName.WORKER_TOOL,
        DependencyName.WORKER_ARTIFACT,
    }
    try:
        statuses = await runtime.dependencies()
        observed = [s for s in statuses if s.name in required]
        if (
            len(observed) != len(required)
            or {s.name for s in observed} != required
            or any(s.status != ServiceStatus.OK for s in observed)
            or runtime.temporal_client is None
        ):
            raise EvaluationRunUnavailable("Required M3 infrastructure or Worker is unavailable")
        client = runtime.temporal_client
        roles: tuple[WorkerRole, ...] = ("agent", "tool", "artifact")
        queues: list[tuple[WorkerRole, str, TaskQueueType.ValueType]] = (
            [
                (role, queue, kind)
                for role in roles
                for queue, kind in required_worker_queues("m3", role)
            ]
            if usage_based
            else [("agent", COGNITIVE_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY)]
        )

        async def describe(queue: str, kind: TaskQueueType.ValueType) -> DescribeTaskQueueResponse:
            return await asyncio.wait_for(
                client.workflow_service.describe_task_queue(
                    DescribeTaskQueueRequest(
                        namespace=client.namespace,
                        task_queue=TaskQueue(name=queue),
                        task_queue_type=kind,
                    )
                ),
                timeout=3,
            )

        responses = await asyncio.gather(*(describe(queue, kind) for _, queue, kind in queues))
        bindings: set[UUID] = set()
        for (role, queue, _), response in zip(queues, responses, strict=True):
            current = [
                p
                for p in response.pollers
                if has_recent_native_poller(response, identity=p.identity)
            ]
            if not current:
                raise EvaluationRunUnavailable("Current compatible Worker pollers are unavailable")
            for poller in current:
                binding = profiled_worker_instance(poller.identity, role, usage_based=usage_based)
                if binding is None:
                    raise EvaluationRunUnavailable(
                        "Cognition or Worker input profile differs"
                        if usage_based
                        else "Cognition poller has no exact inventory binding"
                    )
                if queue == COGNITIVE_TASK_QUEUE:
                    bindings.add(binding)
        if not bindings or len(bindings) > 32:
            raise EvaluationRunUnavailable("Current cognition inventory bindings are unavailable")
        capture = installed_m1_capture()
        if usage_based and capture is not None and source.prospective_run_id is not None:
            for (_, queue, kind), response in zip(queues, responses, strict=True):
                capture.runtime_pollers(
                    source.prospective_run_id,
                    client.namespace,
                    queue,
                    kind,
                    response.SerializeToString(deterministic=True),
                )
    except EvaluationRunUnavailable:
        raise
    except Exception:
        raise EvaluationRunUnavailable("Native M3 readiness observation is unavailable") from None
    if usage_based:
        approval = getattr(runtime.settings, "m3_first_business_approval", None)
        decision = {}
        if approval and runtime.settings.env == "development":
            configured = FirstBusinessApproval.model_validate_json(approval)
            if source.prospective_run_id == configured.run_id:
                decision["first_business"] = configured
        await require_evaluation_model_funds(
            session,
            source,
            frozenset(bindings),
            usage_based=True,
            reference_prices=FrozenPublicModelPrices(),
            **decision,
        )
    else:
        await require_evaluation_model_funds(session, source, frozenset(bindings))
