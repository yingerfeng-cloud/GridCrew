"""API queue-group units; real process/Collector evidence is separate."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from google.protobuf.timestamp_pb2 import Timestamp
from gridcrew_api.runtime import InfrastructureRuntime
from gridcrew_config import Settings
from gridcrew_contracts import DependencyName, ServiceStatus
from gridcrew_temporal_workflows import TASK_CONTROL_TASK_QUEUE, TASK_WORKFLOW_TASK_QUEUE
from gridcrew_temporal_workflows.tracing import GridCrewTracingInterceptor
from pydantic import SecretStr
from temporalio.api.taskqueue.v1 import PollerInfo
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest, DescribeTaskQueueResponse
from temporalio.client import Client


async def test_actual_api_connection_installs_trace_only_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = object.__new__(InfrastructureRuntime)
    runtime.settings = Settings(
        database_url=SecretStr("postgresql+asyncpg://unit/unit"),
        s3_access_key=SecretStr("unit"),
        s3_secret_key=SecretStr("unit"),
    )
    runtime.observability = Mock()
    connect = AsyncMock(side_effect=ConnectionError("synthetic unavailable"))
    monkeypatch.setattr(Client, "connect", connect)
    await runtime._connect_temporal()
    assert runtime.temporal_client is None
    interceptors = connect.call_args.kwargs["interceptors"]
    assert len(interceptors) == 1
    assert isinstance(interceptors[0], GridCrewTracingInterceptor)


@pytest.mark.parametrize("missing_queue", [None, TASK_CONTROL_TASK_QUEUE, TASK_WORKFLOW_TASK_QUEUE])
async def test_api_requires_both_smoke_and_formal_queues(missing_queue: str | None) -> None:
    stamp = Timestamp()
    stamp.FromDatetime(datetime.now(UTC))

    async def describe(request: DescribeTaskQueueRequest) -> DescribeTaskQueueResponse:
        assert request.namespace == "unit-test-namespace"
        return DescribeTaskQueueResponse(
            pollers=[]
            if request.task_queue.name == missing_queue
            else [PollerInfo(identity="unit-worker", last_access_time=stamp)]
        )

    rpc = AsyncMock(side_effect=describe)
    runtime = object.__new__(InfrastructureRuntime)
    runtime.settings = Settings(
        temporal_namespace="unit-test-namespace",
        database_url=SecretStr("postgresql+asyncpg://unit/unit"),
        s3_access_key=SecretStr("unit"),
        s3_secret_key=SecretStr("unit"),
    )
    runtime.temporal_client = cast(Client, Mock(workflow_service=Mock(describe_task_queue=rpc)))
    statuses = {status.name: status.status for status in await runtime._worker_statuses()}
    assert rpc.await_count == 6
    expected_bad = (
        DependencyName.WORKER_TOOL
        if missing_queue == TASK_CONTROL_TASK_QUEUE
        else DependencyName.WORKER_AGENT
        if missing_queue is not None
        else None
    )
    assert all(
        status == (ServiceStatus.UNAVAILABLE if name == expected_bad else ServiceStatus.OK)
        for name, status in statuses.items()
    )
