"""Native Schedule occurrences create the same formal Task, never another kernel."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from gridcrew_contracts import StartScheduleOccurrenceInput
from gridcrew_contracts.formal_schedules import (
    FormalScheduleOccurrenceOrigin,
    FormalScheduleRevisionDocument,
    NativeScheduleStart,
    occurrence_identity,
    occurrence_task_request,
)
from gridcrew_contracts.formal_tasks import CreateFormalTaskRequest, formal_task_identity
from gridcrew_domain import ActorType

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidMutation,
    ResourceConflict,
    ResourceNotFound,
    TaskRecord,
)
from gridcrew_application.formal_tasks import (
    CREATION_SECONDS,
    FormalTaskAuthorization,
    FormalTaskService,
    FormalTaskSource,
)
from gridcrew_application.policy import Action


@dataclass(frozen=True, slots=True)
class FormalScheduleOccurrence:
    task: TaskRecord
    origin: FormalScheduleOccurrenceOrigin


class NativeScheduleSource(Protocol):
    async def verify(
        self, request: StartScheduleOccurrenceInput, temporal_schedule_id: str, activity_id: str
    ) -> NativeScheduleStart: ...


class FormalScheduleOccurrenceStore(Protocol):
    async def temporal_identity(self, tenant: UUID, schedule: UUID) -> str: ...
    async def revision(self, start: NativeScheduleStart) -> FormalScheduleRevisionDocument: ...
    async def recover(self, start: NativeScheduleStart) -> FormalScheduleOccurrence | None: ...
    async def origin(self, start: NativeScheduleStart) -> FormalScheduleOccurrenceOrigin: ...
    async def source(
        self,
        tenant: UUID,
        request: CreateFormalTaskRequest,
        revision: FormalScheduleRevisionDocument,
    ) -> FormalTaskSource: ...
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
    ) -> FormalScheduleOccurrence: ...


class FormalScheduleOccurrenceService:
    def __init__(
        self,
        tasks: FormalTaskService,
        store: FormalScheduleOccurrenceStore,
        native: NativeScheduleSource,
    ) -> None:
        self.tasks, self.store, self.native = tasks, store, native

    async def start(
        self,
        request: StartScheduleOccurrenceInput,
        *,
        activity_id: str,
        trace_parent: str | None = None,
    ) -> FormalScheduleOccurrence:
        if request.schema_version != 2:
            raise InvalidMutation("Formal Schedule occurrence requires the original v2 wrapper")
        async with asyncio.timeout(CREATION_SECONDS):
            temporal_id = await self.store.temporal_identity(request.tenant_id, request.schedule_id)
            start = await self.native.verify(request, temporal_id, activity_id)
            if (
                start.tenant_id,
                start.schedule_id,
                start.revision,
                start.workflow_id,
                start.run_id,
            ) != (
                request.tenant_id,
                request.schedule_id,
                request.revision,
                request.workflow_id,
                request.run_id,
            ):
                raise InvalidMutation("Native source has another original Schedule invocation")
            past = await self.store.recover(start)
            if past is not None:
                # A trusted native retry confirms a past commit, without new use authority.
                return past
            revision = await self.store.revision(start)
            origin = await self.store.origin(start)
            request_body = occurrence_task_request(revision, origin)
            _, key = occurrence_identity(
                origin.tenant_id, origin.schedule_id, origin.occurrence_key
            )
            task_id = formal_task_identity(origin.tenant_id, revision.service_principal_id, key)
            subject = AuthorizationSubject(
                revision.service_principal_id,
                ActorType.SERVICE,
                AuthenticationMethod.SERVICE_BEARER,
                origin.tenant_id,
                f"formal-schedule-occurrence:{task_id}",
                str(task_id),
                trace_parent.split("-")[1] if trace_parent else request.run_id,
                trace_parent,
            )
            source = await self.store.source(origin.tenant_id, request_body, revision)

            async def verify() -> FormalTaskAuthorization:
                return await self.tasks.qualify_selection(
                    subject, task_id, request_body, source, Action.TASK_CREATE, schedule=revision
                )

            async def native_fence() -> FormalScheduleOccurrenceOrigin:
                if await self.native.verify(request, temporal_id, activity_id) != start:
                    raise ResourceConflict("Native Schedule source changed during Task creation")
                return origin

            try:
                authority = await verify()
                return await self.store.create(
                    subject,
                    task_id,
                    request_body,
                    source,
                    authority,
                    key,
                    origin,
                    verify,
                    native_fence,
                )
            except (AuthorizationDenied, InvalidMutation, ResourceConflict, ResourceNotFound):
                # Another trusted attempt may have committed before the denial/ACK loss.
                past = await self.store.recover(start)
                if past is None:
                    raise
                return past
