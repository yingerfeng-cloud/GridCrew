"""Transaction-scoped locks for append-only command and approval identities."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def lock_command(session: AsyncSession, tenant_id: UUID, command_id: UUID) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"task-command:{tenant_id}:{command_id}"},
    )


async def lock_approval(session: AsyncSession, tenant_id: UUID, approval_id: UUID) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"approval:{tenant_id}:{approval_id}"},
    )
