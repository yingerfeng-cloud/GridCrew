"""One Task-wide count for legacy Tool attempts and every publication physical send."""

from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_contracts.task_publication_dispatches import PUBLICATION_SEND_OPERATION
from gridcrew_contracts.task_publication_previews import PREVIEW_OPERATION
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.models import ActivityOperation


async def used_tool_operations(session: AsyncSession, tenant_id: UUID, task_id: UUID) -> int:
    legacy = await session.scalar(
        select(func.count())
        .select_from(ToolCallAttempt)
        .where(ToolCallAttempt.tenant_id == tenant_id, ToolCallAttempt.task_id == task_id)
    )
    previews = await session.scalar(
        select(func.count())
        .select_from(ActivityOperation)
        .where(
            ActivityOperation.tenant_id == tenant_id,
            ActivityOperation.task_id == task_id,
            ActivityOperation.operation_type.in_((PREVIEW_OPERATION, PUBLICATION_SEND_OPERATION)),
            ActivityOperation.attempt_count > 0,
        )
    )
    if any(type(v) is not int or v < 0 for v in (legacy, previews)):
        raise InvalidMutation("Task tool operation facts are unavailable or invalid")
    assert isinstance(legacy, int) and isinstance(previews, int)
    return legacy + previews
