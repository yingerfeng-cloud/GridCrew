"""Native-source reads and the existing formal Task atomic writer."""

from collections.abc import Awaitable, Callable
from datetime import UTC
from uuid import UUID

from gridcrew_application import (
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceNotFound,
)
from gridcrew_application.formal_schedule_occurrences import FormalScheduleOccurrence
from gridcrew_application.formal_tasks import FormalTaskAuthorization, FormalTaskSource
from gridcrew_contracts.formal_schedules import (
    FormalScheduleOccurrenceOrigin,
    FormalScheduleRevisionDocument,
    NativeScheduleStart,
)
from gridcrew_contracts.formal_tasks import CreateFormalTaskRequest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.formal_schedule_models import FormalScheduleOccurrenceSource
from gridcrew_persistence.formal_schedule_occurrence_sources import read_formal_schedule_occurrence
from gridcrew_persistence.formal_schedule_sources import read_formal_schedule_revision
from gridcrew_persistence.formal_task_sources import read_formal_task_binding
from gridcrew_persistence.formal_tasks import SqlFormalTasks
from gridcrew_persistence.models import ScheduleBinding, ScheduleOccurrence, Task
from gridcrew_persistence.schedules import SqlScheduleStore
from gridcrew_persistence.tasks import _task_record


class SqlFormalScheduleOccurrences:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], authorization: AuthorizationService
    ) -> None:
        self.sessions = sessions
        self.tasks = SqlFormalTasks(sessions, authorization)
        self.schedules = SqlScheduleStore(sessions)

    async def temporal_identity(self, tenant: UUID, schedule: UUID) -> str:
        async with self.sessions() as session:
            binding = await session.get(ScheduleBinding, schedule)
            if binding is None or binding.tenant_id != tenant:
                raise ResourceNotFound("Formal Schedule original identity is unavailable")
            return binding.temporal_schedule_id

    async def revision(self, start: NativeScheduleStart) -> FormalScheduleRevisionDocument:
        async with self.sessions() as session:
            return await read_formal_schedule_revision(
                session, start.tenant_id, start.schedule_id, start.revision
            )

    async def recover(self, start: NativeScheduleStart) -> FormalScheduleOccurrence | None:
        async with self.sessions() as session:
            rows = list(
                (
                    await session.scalars(
                        select(ScheduleOccurrence)
                        .join(
                            FormalScheduleOccurrenceSource,
                            (
                                FormalScheduleOccurrenceSource.tenant_id
                                == ScheduleOccurrence.tenant_id
                            )
                            & (
                                FormalScheduleOccurrenceSource.task_id == ScheduleOccurrence.task_id
                            ),
                        )
                        .where(
                            ScheduleOccurrence.tenant_id == start.tenant_id,
                            ScheduleOccurrence.schedule_id == start.schedule_id,
                            ScheduleOccurrence.scheduled_at == start.scheduled_at,
                            FormalScheduleOccurrenceSource.revision == start.revision,
                        )
                    )
                ).all()
            )
            if len(rows) > 1:
                raise InvalidMutation("Native Schedule slot has ambiguous original Task sources")
            if not rows:
                return None
            task = await session.get(Task, rows[0].task_id)
            if task is None or task.tenant_id != start.tenant_id:
                raise InvalidMutation("Native Schedule slot has no original Task")
            binding = await read_formal_task_binding(session, task)
            origin = await read_formal_schedule_occurrence(session, task, binding)
            if (origin.tenant_id, origin.schedule_id, origin.revision, origin.scheduled_at) != (
                start.tenant_id,
                start.schedule_id,
                start.revision,
                start.scheduled_at,
            ) or (
                (origin.workflow_id, origin.run_id) == (start.workflow_id, start.run_id)
                and origin.native_start_checksum != start.native_start_checksum
            ):
                raise InvalidMutation("Native Schedule recovery has another original start")
            return FormalScheduleOccurrence(await _task_record(session, task), origin)

    async def origin(self, start: NativeScheduleStart) -> FormalScheduleOccurrenceOrigin:
        manual = await self.schedules.get_manual_trigger(
            start.tenant_id, start.schedule_id, start.scheduled_at, start.revision
        )
        backfill = (
            False
            if manual
            else await self.schedules.is_backfill_occurrence(
                start.tenant_id, start.schedule_id, start.scheduled_at, start.revision
            )
        )
        key = (
            f"manual:{manual}"
            if manual
            else (
                "scheduled:" + start.scheduled_at.astimezone(UTC).isoformat(timespec="microseconds")
            )
        )
        return FormalScheduleOccurrenceOrigin(
            **start.model_dump(),
            occurrence_key=key,
            trigger_kind="manual" if manual else "backfill" if backfill else "scheduled",
        )

    async def source(
        self,
        tenant: UUID,
        request: CreateFormalTaskRequest,
        revision: FormalScheduleRevisionDocument,
    ) -> FormalTaskSource:
        return await self.tasks.source_for_schedule(tenant, request, revision)

    async def create(
        self,
        subject: AuthorizationSubject,
        task_id: UUID,
        request: CreateFormalTaskRequest,
        source: FormalTaskSource,
        authority: FormalTaskAuthorization,
        key: str,
        origin: FormalScheduleOccurrenceOrigin,
        verify_current: Callable[[], Awaitable[FormalTaskAuthorization]],
        verify_native: Callable[[], Awaitable[FormalScheduleOccurrenceOrigin]],
    ) -> FormalScheduleOccurrence:
        task = await self.tasks.create(
            subject,
            task_id,
            request,
            source,
            authority,
            key,
            verify_current,
            origin=origin,
            verify_native=verify_native,
        )
        async with self.sessions() as session:
            stored = await session.get(Task, task.id)
            if stored is None:
                raise InvalidMutation("Native Schedule Task commit is unavailable")
            binding = await read_formal_task_binding(session, stored)
            return FormalScheduleOccurrence(
                task, await read_formal_schedule_occurrence(session, stored, binding)
            )
