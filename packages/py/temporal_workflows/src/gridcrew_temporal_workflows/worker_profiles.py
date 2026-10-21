"""Explicit process capability profiles; native liveness is never execution permission."""

from typing import Literal
from uuid import UUID, uuid4

from gridcrew_contracts.employee_publications import PUBLICATION_QUEUE
from gridcrew_contracts.evaluation_workflow import EVALUATION_QUEUE
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.workflowservice.v1 import DescribeTaskQueueResponse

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
from gridcrew_temporal_workflows.worker_health import has_recent_native_poller

WorkerRole = Literal["agent", "tool", "artifact"]
RuntimeProfile = Literal["core", "m3"]
QueueRequirement = tuple[str, TaskQueueType.ValueType]


def required_worker_queues(
    profile: RuntimeProfile, role: WorkerRole
) -> tuple[QueueRequirement, ...]:
    if profile not in {"core", "m3"} or role not in {"agent", "tool", "artifact"}:
        raise ValueError("Unknown worker runtime profile or role")
    activity, workflow = (
        TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY,
        TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW,
    )
    core: dict[WorkerRole, tuple[QueueRequirement, ...]] = {
        "agent": ((AGENT_TASK_QUEUE, workflow), (TASK_WORKFLOW_TASK_QUEUE, workflow)),
        "tool": ((TOOL_TASK_QUEUE, activity), (TASK_CONTROL_TASK_QUEUE, activity)),
        "artifact": ((ARTIFACT_TASK_QUEUE, activity), (TASK_ARTIFACT_TASK_QUEUE, activity)),
    }
    additions: dict[WorkerRole, tuple[QueueRequirement, ...]] = {
        "agent": (
            (COGNITIVE_TASK_QUEUE, activity),
            (EVALUATION_QUEUE, activity),
            (PUBLICATION_QUEUE, activity),
        ),
        "tool": ((TASK_TOOL_TASK_QUEUE, activity),),
        "artifact": (),
    }
    return core[role] + (additions[role] if profile == "m3" else ())


def runtime_worker_identity(profile: RuntimeProfile, role: WorkerRole) -> str | None:
    required_worker_queues(profile, role)
    return f"gridcrew-m3-{role}:{uuid4().hex}" if profile == "m3" else None


def has_profiled_native_poller(
    response: DescribeTaskQueueResponse, profile: RuntimeProfile, role: WorkerRole
) -> bool:
    required_worker_queues(profile, role)
    if profile == "core":
        return has_recent_native_poller(response)
    matching = DescribeTaskQueueResponse()
    prefix = f"gridcrew-m3-{role}:"
    for poller in response.pollers:
        if not poller.identity.startswith(prefix):
            continue
        value = poller.identity[len(prefix) :]
        try:
            instance = UUID(hex=value)
        except ValueError:
            continue
        if len(value) == 32 and instance.hex == value and instance.version == 4:
            matching.pollers.append(poller)
    return has_recent_native_poller(matching)
