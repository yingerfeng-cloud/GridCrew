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


def worker_profile_prefix(role: WorkerRole, *, usage_based: bool = False) -> str:
    if role not in {"agent", "tool", "artifact"} or type(usage_based) is not bool:
        raise ValueError("Unknown worker role or input profile")
    return f"gridcrew-m3-{role}{'-usage-v2' if usage_based else ''}:"


def profiled_worker_instance(
    identity: str, role: WorkerRole, *, usage_based: bool = False
) -> UUID | None:
    prefix = worker_profile_prefix(role, usage_based=usage_based)
    if not identity.startswith(prefix):
        return None
    value = identity[len(prefix) :]
    try:
        instance = UUID(hex=value)
    except ValueError:
        return None
    return (
        instance if len(value) == 32 and instance.hex == value and instance.version == 4 else None
    )


def runtime_worker_identity(
    profile: RuntimeProfile, role: WorkerRole, *, usage_based: bool = False
) -> str | None:
    required_worker_queues(profile, role)
    if usage_based and profile != "m3":
        raise ValueError("Observed usage Worker requires the M3 runtime")
    return (
        f"{worker_profile_prefix(role, usage_based=usage_based)}{uuid4().hex}"
        if profile == "m3"
        else None
    )


def has_profiled_native_poller(
    response: DescribeTaskQueueResponse,
    profile: RuntimeProfile,
    role: WorkerRole,
    *,
    usage_based: bool = False,
) -> bool:
    required_worker_queues(profile, role)
    if usage_based and profile != "m3":
        raise ValueError("Observed usage Worker requires the M3 runtime")
    if profile == "core":
        return has_recent_native_poller(response)
    matching = DescribeTaskQueueResponse()
    for poller in response.pollers:
        if profiled_worker_instance(poller.identity, role, usage_based=usage_based) is not None:
            matching.pollers.append(poller)
        elif usage_based and has_recent_native_poller(response, identity=poller.identity):
            return False
    return has_recent_native_poller(matching)
