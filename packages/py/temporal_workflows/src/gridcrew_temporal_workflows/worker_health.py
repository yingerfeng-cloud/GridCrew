"""Read-only native queue observations outside Workflow sandbox execution."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest, DescribeTaskQueueResponse
from temporalio.client import Client


def has_recent_native_poller(
    response: DescribeTaskQueueResponse, *, identity: str | None = None
) -> bool:
    now = datetime.now(UTC)
    return any(
        (identity is None or poller.identity == identity)
        and poller.HasField("last_access_time")
        and -5 <= (now - poller.last_access_time.ToDatetime(tzinfo=UTC)).total_seconds() <= 90
        for poller in response.pollers
    )


async def probe_owned_pollers(
    client: Client, queues: Sequence[tuple[str, TaskQueueType.ValueType]]
) -> bool:
    """Only this process's recent pollers on every required queue count as ready.

    Queue observations do not complete, cancel or schedule any business Task.
    A cached other process's poller is not evidence of this Worker being ready.
    """
    if not queues or not await client.service_client.check_health():
        return False
    for name, kind in queues:
        response = await client.workflow_service.describe_task_queue(
            DescribeTaskQueueRequest(
                namespace=client.namespace,
                task_queue=TaskQueue(name=name),
                task_queue_type=kind,
            )
        )
        if not has_recent_native_poller(response, identity=client.identity):
            return False
    return True
