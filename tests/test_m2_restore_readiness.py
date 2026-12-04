from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from temporalio.api.taskqueue.v1 import PollerInfo
from temporalio.api.workflowservice.v1 import DescribeTaskQueueResponse
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode

from tests.integration.m2_restore_readiness import wait_for_owned_restore_poller


@pytest.mark.asyncio
async def test_restore_readiness_requires_this_exact_owned_poller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    method = AsyncMock(
        side_effect=[
            DescribeTaskQueueResponse(pollers=[PollerInfo(identity="other-worker")]),
            DescribeTaskQueueResponse(pollers=[PollerInfo(identity="owned-worker")]),
        ]
    )
    sleeper = AsyncMock()
    monkeypatch.setattr("tests.integration.m2_restore_readiness.asyncio.sleep", sleeper)
    client = cast(
        Client,
        SimpleNamespace(
            namespace="owned", workflow_service=SimpleNamespace(describe_task_queue=method)
        ),
    )
    assert (
        await wait_for_owned_restore_poller(client, queue="owned-queue", identity="owned-worker")
        >= 0
    )
    assert method.await_count == 2 and sleeper.await_count == 1
    assert method.call_args.args[0].namespace == "owned"
    assert method.call_args.args[0].task_queue.name == "owned-queue"
    assert method.call_args.kwargs["retry"] is False
    assert method.call_args.kwargs["timeout"].total_seconds() == 3


@pytest.mark.asyncio
async def test_restore_readiness_does_not_retry_permission_denied() -> None:
    method = AsyncMock(
        side_effect=RPCError("synthetic denial", RPCStatusCode.PERMISSION_DENIED, b"")
    )
    client = cast(
        Client,
        SimpleNamespace(
            namespace="owned", workflow_service=SimpleNamespace(describe_task_queue=method)
        ),
    )
    with pytest.raises(RPCError):
        await wait_for_owned_restore_poller(client, queue="owned-queue", identity="owned-worker")
    assert method.await_count == 1
