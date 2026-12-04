"""Read original immutable preparation facts; these references never grant execution."""

from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_application import IdempotencyConflict
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_agent_checkpoint import (
    TaskAgentRestoreDocument,
    task_agent_restore_checksum,
)
from gridcrew_contracts.task_agent_inputs import TaskAgentPreparationDocument
from gridcrew_contracts.task_agent_resume import TaskAgentResumeDocument, task_agent_resume_checksum
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import ActivityOperation, Task

NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/task-agent/preparation/v1")
OPERATION = "task_agent_prepare"
PreparationDocument = (
    TaskAgentPreparationDocument | TaskAgentResumeDocument | TaskAgentRestoreDocument
)


def preparation_operation_id(task: Task) -> UUID:
    return uuid5(NAMESPACE, f"{task.tenant_id}:{task.id}:{task.input_digest}:initial-plan")


def resume_preparation_operation_id(inputs: ModelCallInputs) -> UUID:
    c = inputs.context
    return uuid5(
        NAMESPACE,
        f"{c.scope.tenant_id}:{c.owner_id}:{c.input_digest}:input-plan-{c.input_revision}",
    )


def restore_preparation_operation_id(inputs: ModelCallInputs) -> UUID:
    c = inputs.context
    return uuid5(
        NAMESPACE, f"{c.scope.tenant_id}:{c.owner_id}:{c.input_digest}:restore:{c.run_generation}"
    )


def bootstrap_preparation_id(task: Task, bootstrap: TaskAgentBootstrap) -> UUID:
    if bootstrap.preparation_operation_id is not None:
        return bootstrap.preparation_operation_id
    # Original bootstrap wire carried no operation ID. Its actual stable facts
    # still have the same identity; no checksum or budget assertion is invented.
    return (
        preparation_operation_id(task)
        if bootstrap.inputs.context.input_revision == 1
        else resume_preparation_operation_id(bootstrap.inputs)
    )


def preparation_started_at(document: PreparationDocument) -> datetime:
    if isinstance(document, TaskAgentPreparationDocument):
        return document.prepared_at
    if isinstance(document, TaskAgentResumeDocument):
        return document.request.resumed_at
    return document.restored_at


async def read_preparation(
    session: AsyncSession,
    task: Task,
    identity: UUID,
) -> tuple[ActivityOperation, PreparationDocument]:
    row = await session.get(ActivityOperation, (task.tenant_id, identity))
    if (
        row is None
        or row.external_receipt is None
        or (row.tenant_id, row.operation_id, row.task_id, row.target_type, row.target_id, row.state)
        != (
            task.tenant_id,
            identity,
            task.id,
            "employee_release",
            task.employee_release_id,
            "applied",
        )
    ):
        raise IdempotencyConflict("Original cognition preparation is unavailable or differs")
    types: dict[
        str,
        type[TaskAgentPreparationDocument]
        | type[TaskAgentResumeDocument]
        | type[TaskAgentRestoreDocument],
    ] = {
        OPERATION: TaskAgentPreparationDocument,
        "task_agent_resume": TaskAgentResumeDocument,
        "task_agent_restore": TaskAgentRestoreDocument,
    }
    kind = types.get(row.operation_type)
    if kind is None:
        raise IdempotencyConflict("Unsupported original cognition preparation fact")
    try:
        doc = kind.model_validate(row.external_receipt)
    except ValueError:
        raise IdempotencyConflict("Original cognition preparation document is invalid") from None
    c = doc.bootstrap.inputs.context
    request_hash = (
        task.input_digest
        if isinstance(doc, TaskAgentPreparationDocument)
        else (
            task_agent_resume_checksum(doc.request)
            if isinstance(doc, TaskAgentResumeDocument)
            else task_agent_restore_checksum(doc.request)
        )
    )
    if (
        row.result_digest != payload_checksum(doc.model_dump(mode="json"))
        or row.request_hash != request_hash
        or doc.bootstrap.preparation_operation_id not in {None, identity}
        or (
            c.scope.tenant_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            c.owner_id,
            c.release.object_id,
        )
        != (
            task.tenant_id,
            task.organization_id,
            task.workspace_id,
            task.id,
            task.employee_release_id,
        )
    ):
        raise IdempotencyConflict("Original cognition preparation checksum or scope differs")
    return row, doc
