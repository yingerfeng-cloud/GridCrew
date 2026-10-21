"""Read actual infrastructure and enabled cognition inventory identities; no model I/O."""

import asyncio
from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from gridcrew_application.evaluation_runs import EvaluationRunSource, EvaluationRunUnavailable
from gridcrew_config import Settings
from gridcrew_contracts import DependencyName, DependencyStatus, ServiceStatus
from gridcrew_persistence.evaluation_start_admission import require_evaluation_model_funds
from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
from gridcrew_temporal_workflows.worker_health import has_recent_native_poller
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
from temporalio.client import Client


class EvaluationStartRuntime(Protocol):
    settings: Settings
    temporal_client: Client | None

    async def dependencies(self) -> Sequence[DependencyStatus]: ...


async def require_evaluation_dispatch(
    runtime: EvaluationStartRuntime, session: AsyncSession, source: EvaluationRunSource
) -> None:
    if runtime.settings.runtime_profile != "m3":
        raise EvaluationRunUnavailable("Evaluation dispatch requires the complete M3 runtime")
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
        response = await asyncio.wait_for(
            client.workflow_service.describe_task_queue(
                DescribeTaskQueueRequest(
                    namespace=client.namespace,
                    task_queue=TaskQueue(name=COGNITIVE_TASK_QUEUE),
                    task_queue_type=TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY,
                )
            ),
            timeout=3,
        )
        bindings: set[UUID] = set()
        for poller in response.pollers:
            if not has_recent_native_poller(response, identity=poller.identity):
                continue
            prefix = "gridcrew-m3-agent:"
            value = poller.identity.removeprefix(prefix)
            try:
                binding = UUID(hex=value)
            except ValueError:
                raise EvaluationRunUnavailable(
                    "Cognition poller has no exact inventory binding"
                ) from None
            if (
                not poller.identity.startswith(prefix)
                or binding.hex != value
                or binding.version != 4
            ):
                raise EvaluationRunUnavailable("Cognition poller has no exact inventory binding")
            bindings.add(binding)
        if not bindings or len(bindings) > 32:
            raise EvaluationRunUnavailable("Current cognition inventory bindings are unavailable")
    except EvaluationRunUnavailable:
        raise
    except Exception:
        raise EvaluationRunUnavailable("Native M3 readiness observation is unavailable") from None
    await require_evaluation_model_funds(session, source, frozenset(bindings))
