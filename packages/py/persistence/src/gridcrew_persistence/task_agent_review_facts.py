"""Immutable review revision references; no human or Task lifecycle mutation."""

from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_application.task_input_revisions import task_agent_revision_digest
from gridcrew_contracts.task_agent_review import TaskAgentReviewDocument, task_agent_review_checksum
from gridcrew_contracts.task_agent_review_values import (
    TaskAgentReviewInputSchema,
    TaskAgentReviewInputValues,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import ActivityOperation, Task

OPERATION = "task_agent_review_input"


async def read_review_document(
    session: AsyncSession,
    task: Task,
    schema: TaskAgentReviewInputSchema,
    values: TaskAgentReviewInputValues,
) -> TaskAgentReviewDocument:
    row = await session.get(ActivityOperation, (task.tenant_id, schema.request_id))
    if row is None:
        raise ResourceNotFound("Original review input operation is unavailable")
    document = TaskAgentReviewDocument.model_validate(row.external_receipt)
    if (
        (document.input_schema, document.values) != (schema, values)
        or (
            row.tenant_id,
            row.operation_id,
            row.task_id,
            row.operation_type,
            row.target_type,
            row.target_id,
            row.state,
            row.request_hash,
            row.result_digest,
            row.first_run_id,
            row.completed_run_id,
        )
        != (
            task.tenant_id,
            schema.request_id,
            task.id,
            OPERATION,
            "input_revision",
            schema.revision_id,
            "applied",
            task_agent_review_checksum(document.request),
            payload_checksum(document.model_dump(mode="json")),
            schema.origin.parent.run_id,
            schema.origin.parent.run_id,
        )
        or document.revision.input_digest
        != task_agent_revision_digest(task.id, schema.input_revision, schema, values)
    ):
        raise InvalidMutation("Review input differs from its immutable original operation")
    return document
