"""Bounded real native poller observation, not a Server/business timeout change."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode


async def wait_for_owned_restore_poller(client: Client, *, queue: str, identity: str) -> float:
    started = asyncio.get_running_loop().time()
    async with asyncio.timeout(90):
        while True:
            try:
                response = await client.workflow_service.describe_task_queue(
                    DescribeTaskQueueRequest(
                        namespace=client.namespace,
                        task_queue=TaskQueue(name=queue),
                        task_queue_type=TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW,
                    ),
                    retry=False,
                    timeout=timedelta(seconds=3),
                )
                if any(poller.identity == identity for poller in response.pollers):
                    return asyncio.get_running_loop().time() - started
            except RPCError as error:
                if error.status not in {RPCStatusCode.UNAVAILABLE, RPCStatusCode.DEADLINE_EXCEEDED}:
                    raise
            await asyncio.sleep(0.2)
