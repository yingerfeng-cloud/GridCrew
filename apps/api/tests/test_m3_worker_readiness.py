"""Native response-shaped queue checks; transport and process startup are explicit doubles."""

from datetime import UTC, datetime, timedelta
from types import ModuleType
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from google.protobuf.timestamp_pb2 import Timestamp
from gridcrew_api.runtime import InfrastructureRuntime
from gridcrew_contracts import DependencyName, ServiceStatus
from gridcrew_contracts.employee_publications import PUBLICATION_QUEUE
from gridcrew_contracts.evaluation_workflow import EVALUATION_QUEUE
from gridcrew_temporal_workflows.constants import (
    AGENT_TASK_QUEUE,
    ARTIFACT_TASK_QUEUE,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
    TOOL_TASK_QUEUE,
)
from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
from gridcrew_temporal_workflows.worker_profiles import WorkerRole, runtime_worker_identity
from gridcrew_worker_agent import main as agent
from gridcrew_worker_artifact import main as artifact
from gridcrew_worker_tool import main as tool
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import PollerInfo
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest, DescribeTaskQueueResponse
from temporalio.client import Client

from scripts.generate_openapi import generated_settings

INSTANCE = "7cc1214f75264865b835140810be6dc6"
AGENT = {
    AGENT_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
    COGNITIVE_TASK_QUEUE,
    EVALUATION_QUEUE,
    PUBLICATION_QUEUE,
}
TOOL = {TOOL_TASK_QUEUE, TASK_CONTROL_TASK_QUEUE, TASK_TOOL_TASK_QUEUE}
ARTIFACT = {ARTIFACT_TASK_QUEUE, TASK_ARTIFACT_TASK_QUEUE}


def test_runtime_profile_is_explicit_and_rejects_unknown_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GRIDCREW_RUNTIME_PROFILE", raising=False)
    assert generated_settings().runtime_profile == "core"
    monkeypatch.setenv("GRIDCREW_RUNTIME_PROFILE", "m3")
    assert generated_settings().runtime_profile == "m3"
    monkeypatch.setenv("GRIDCREW_RUNTIME_PROFILE", "unsupported")
    with pytest.raises(ValueError):
        generated_settings()


@pytest.mark.parametrize("role", ["agent", "tool", "artifact"])
def test_m3_process_identity_is_explicit_unique_and_role_scoped(role: WorkerRole) -> None:
    assert runtime_worker_identity("core", role) is None
    first, second = runtime_worker_identity("m3", role), runtime_worker_identity("m3", role)
    assert first is not None and first.startswith(f"gridcrew-m3-{role}:")
    assert second is not None and second.startswith(f"gridcrew-m3-{role}:")
    assert first != second


@pytest.mark.parametrize(
    "missing",
    [
        None,
        COGNITIVE_TASK_QUEUE,
        EVALUATION_QUEUE,
        PUBLICATION_QUEUE,
        TASK_TOOL_TASK_QUEUE,
        TASK_ARTIFACT_TASK_QUEUE,
    ],
)
async def test_m3_requires_ten_correctly_typed_profiled_pollers(missing: str | None) -> None:
    async def describe(request: DescribeTaskQueueRequest) -> DescribeTaskQueueResponse:
        queue = request.task_queue.name
        role = "agent" if queue in AGENT else "tool" if queue in TOOL else "artifact"
        expected = (
            TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW
            if queue in {AGENT_TASK_QUEUE, TASK_WORKFLOW_TASK_QUEUE}
            else TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY
        )
        assert request.task_queue_type == expected
        assert request.namespace == "m3-unit"
        stamp = Timestamp()
        stamp.FromDatetime(datetime.now(UTC))
        return DescribeTaskQueueResponse(
            pollers=[]
            if queue == missing
            else [PollerInfo(identity=f"gridcrew-m3-{role}:{INSTANCE}", last_access_time=stamp)]
        )

    rpc = AsyncMock(side_effect=describe)
    runtime = object.__new__(InfrastructureRuntime)
    runtime.settings = generated_settings().model_copy(
        update={"runtime_profile": "m3", "temporal_namespace": "m3-unit"}
    )
    runtime.temporal_client = cast(Client, Mock(workflow_service=Mock(describe_task_queue=rpc)))
    statuses = {s.name: s.status for s in await runtime._worker_statuses()}
    assert rpc.await_count == 10
    assert {call.args[0].task_queue.name for call in rpc.await_args_list} == AGENT | TOOL | ARTIFACT
    unavailable = (
        DependencyName.WORKER_AGENT
        if missing in AGENT
        else DependencyName.WORKER_TOOL
        if missing in TOOL
        else DependencyName.WORKER_ARTIFACT
        if missing in ARTIFACT
        else None
    )
    assert all(
        state == (ServiceStatus.UNAVAILABLE if name == unavailable else ServiceStatus.OK)
        for name, state in statuses.items()
    )


@pytest.mark.parametrize(
    "identity,age",
    [
        ("core-worker", 0),
        (f"gridcrew-m3-tool:{INSTANCE}", 0),
        (f"gridcrew-m3-agent:{INSTANCE}", 120),
        (f"gridcrew-m3-agent:{INSTANCE}", -10),
        ("gridcrew-m3-agent:not-an-instance", 0),
    ],
)
async def test_legacy_other_role_stale_or_future_pollers_cannot_certify_m3_agent(
    identity: str, age: int
) -> None:
    stamp = Timestamp()
    stamp.FromDatetime(datetime.now(UTC) - timedelta(seconds=age))

    async def describe(request: DescribeTaskQueueRequest) -> DescribeTaskQueueResponse:
        role = "tool" if request.task_queue.name in TOOL else "artifact"
        native_identity = (
            identity if request.task_queue.name in AGENT else f"gridcrew-m3-{role}:{INSTANCE}"
        )
        return DescribeTaskQueueResponse(
            pollers=[
                PollerInfo(
                    identity=native_identity,
                    last_access_time=stamp if request.task_queue.name in AGENT else fresh(),
                )
            ]
        )

    runtime = object.__new__(InfrastructureRuntime)
    runtime.settings = generated_settings().model_copy(update={"runtime_profile": "m3"})
    runtime.temporal_client = cast(
        Client, Mock(workflow_service=Mock(describe_task_queue=AsyncMock(side_effect=describe)))
    )
    statuses = {s.name: s.status for s in await runtime._worker_statuses()}
    assert statuses[DependencyName.WORKER_AGENT] == ServiceStatus.UNAVAILABLE
    assert (
        statuses[DependencyName.WORKER_TOOL]
        == statuses[DependencyName.WORKER_ARTIFACT]
        == ServiceStatus.OK
    )


def fresh() -> Timestamp:
    stamp = Timestamp()
    stamp.FromDatetime(datetime.now(UTC))
    return stamp


@pytest.mark.parametrize("module", [agent, tool, artifact], ids=["agent", "tool", "artifact"])
async def test_m3_missing_bindings_rejects_before_any_external_startup(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("M3 must reject missing assets before startup I/O")

    monkeypatch.setattr(module, "configure_observability", forbidden)
    settings = generated_settings().model_copy(update={"runtime_profile": "m3"})
    with pytest.raises(ValueError, match=r"M3.*bindings"):
        await module.run_worker(settings)
