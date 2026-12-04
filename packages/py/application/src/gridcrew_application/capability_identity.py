"""Stable capability operation identity, independent of native Run/attempt or model text."""

import hashlib
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest, TaskAgentStepRequest

NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew.task.capability.registration.v1")


def capability_operation_id(request: TaskAgentStepRequest) -> UUID:
    request = TaskAgentStepRequest.model_validate(request.model_dump())
    c = request.decision.inputs.context
    key = {
        "tenant": str(c.scope.tenant_id),
        "task": str(c.owner_id),
        "release": str(c.release.object_id),
        "purpose": c.purpose,
        "input_revision": c.input_revision,
        "logical_step": c.logical_step,
        "step_key": request.step.step_key,
        "operation": "skill_run" if request.step.capability.kind == "skill" else "tool_call",
    }
    return uuid5(NAMESPACE, hashlib.sha256(assembly_bytes(key)).hexdigest())


def capability_request_hash(request: TaskAgentStepRequest) -> str:
    request = TaskAgentStepRequest.model_validate(request.model_dump())
    return hashlib.sha256(assembly_bytes(request.model_dump(mode="json"))).hexdigest()


def nested_tool_operation_id(request: TaskAgentNestedToolRequest) -> UUID:
    request = TaskAgentNestedToolRequest.model_validate(request.model_dump())
    return uuid5(
        capability_operation_id(request.parent), "nested-tool:" + str(request.tool.object_id)
    )


def nested_tool_request_hash(request: TaskAgentNestedToolRequest) -> str:
    request = TaskAgentNestedToolRequest.model_validate(request.model_dump())
    return hashlib.sha256(assembly_bytes(request.model_dump(mode="json"))).hexdigest()
