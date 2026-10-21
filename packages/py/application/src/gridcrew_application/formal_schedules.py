"""Authorize explicit formal Schedule selections without starting executions."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.formal_schedules import (
    CreateFormalScheduleRequest,
    FormalScheduleRevisionDocument,
    ReviseFormalScheduleRequest,
    formal_schedule_request_checksum,
)
from gridcrew_domain import ActorType

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidMutation,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.formal_tasks import (
    CREATION_SECONDS,
    FormalTaskAuthorization,
    FormalTaskService,
    FormalTaskSource,
    FormalTaskUnavailable,
)
from gridcrew_application.policy import Action
from gridcrew_application.schedules import ScheduleControlReceiptRecord


@dataclass(frozen=True, slots=True)
class FormalScheduleAuthority:
    operator: FormalTaskAuthorization
    service: FormalTaskAuthorization


@dataclass(frozen=True, slots=True)
class FormalScheduleMutation:
    document: FormalScheduleRevisionDocument
    checksum: str
    control: ScheduleControlReceiptRecord


@dataclass(frozen=True, slots=True)
class FormalScheduleHeader:
    schedule_id: UUID
    tenant_id: UUID
    organization_id: UUID
    workspace_id: UUID
    employee_id: UUID
    owner_principal_id: UUID
    service_principal_id: UUID
    business_key: str
    status: str
    employee_status: str


class FormalScheduleStore(Protocol):
    async def header(self, tenant: UUID, schedule: UUID) -> FormalScheduleHeader | None: ...
    async def release_header(
        self, tenant: UUID, release: UUID, employee: UUID
    ) -> tuple[UUID, str]: ...

    async def replay(
        self, subject: AuthorizationSubject, checksum: str, key: str, schedule_id: UUID | None
    ) -> FormalScheduleMutation | None: ...

    async def save(
        self,
        subject: AuthorizationSubject,
        request: CreateFormalScheduleRequest | ReviseFormalScheduleRequest,
        schedule_id: UUID | None,
        source: FormalTaskSource,
        authority: FormalScheduleAuthority,
        key: str,
        verify_current: Callable[[], Awaitable[FormalScheduleAuthority]],
    ) -> FormalScheduleMutation: ...


class FormalScheduleService:
    """Creates/revises immutable configuration; Temporal remains the execution owner.

    Configuration facts precede native control; every control uses current authority.
    """

    def __init__(self, sources: FormalTaskService, store: FormalScheduleStore) -> None:
        self.sources, self.store = sources, store

    async def create(
        self, subject: AuthorizationSubject, request: CreateFormalScheduleRequest, key: str
    ) -> FormalScheduleMutation:
        request = CreateFormalScheduleRequest.model_validate(request.model_dump())
        return await self._save(subject, request, None, key)

    async def revise(
        self,
        subject: AuthorizationSubject,
        schedule_id: UUID,
        request: ReviseFormalScheduleRequest,
        key: str,
    ) -> FormalScheduleMutation:
        request = ReviseFormalScheduleRequest.model_validate(request.model_dump())
        return await self._save(subject, request, schedule_id, key)

    async def _past_permissions(
        self, subject: AuthorizationSubject, past: FormalScheduleMutation
    ) -> None:
        doc = past.document
        permissions = await self.sources.permissions(subject)
        scope = ResourceScope(
            doc.scope.tenant_id, doc.scope.organization_id, doc.scope.workspace_id
        )
        header = await self.store.header(subject.tenant_id, doc.schedule_id)
        if header is None:
            raise ResourceNotFound("Formal Schedule original scope is unavailable")
        for action in (Action.SCHEDULE_MANAGE, Action.SCHEDULE_READ):
            self.sources.require(
                permissions,
                action,
                "schedule",
                doc.schedule_id,
                scope,
                header.owner_principal_id,
                header.status,
            )
        release_owner, release_status = await self.store.release_header(
            subject.tenant_id, doc.request.employee_release_id, doc.employee_id
        )
        for action, kind, identity in (
            (Action.DIGITAL_EMPLOYEE_READ, "digital_employee", doc.employee_id),
            (Action.EMPLOYEE_RELEASE_READ, "employee_release", doc.request.employee_release_id),
        ):
            self.sources.require(
                permissions,
                action,
                kind,
                identity,
                scope,
                header.owner_principal_id
                if action is Action.DIGITAL_EMPLOYEE_READ
                else release_owner,
                header.employee_status
                if action is Action.DIGITAL_EMPLOYEE_READ
                else release_status,
            )
        for ref in (doc.request.goal_input, *doc.request.sources):
            await self.sources.artifacts.get_artifact(subject, ref.artifact_id)
        if await self.sources.permissions(subject) != permissions:
            raise AuthorizationDenied("Schedule receipt read permissions changed")

    async def _save(
        self,
        subject: AuthorizationSubject,
        request: CreateFormalScheduleRequest | ReviseFormalScheduleRequest,
        schedule_id: UUID | None,
        key: str,
    ) -> FormalScheduleMutation:
        if subject.actor_type not in {ActorType.HUMAN, ActorType.SERVICE}:
            raise AuthorizationDenied("Formal Schedule requires a supported actual manager")
        if not key or key != key.strip() or len(key) > 128:
            raise InvalidMutation("Schedule requires a bounded stable Idempotency-Key")
        try:
            async with asyncio.timeout(CREATION_SECONDS):
                await self.sources.permissions(subject)
                checksum = formal_schedule_request_checksum(request, schedule_id)
                past = await self.store.replay(subject, checksum, key, schedule_id)
                if past is not None:
                    await self._past_permissions(subject, past)
                    return past
                if isinstance(request, CreateFormalScheduleRequest):
                    service_id = request.service_principal_id
                    selection_status = None
                else:
                    assert schedule_id is not None
                    header = await self.store.header(subject.tenant_id, schedule_id)
                    if header is None:
                        raise ResourceNotFound("Formal Schedule is unavailable")
                    self.sources.require(
                        await self.sources.permissions(subject),
                        Action.SCHEDULE_MANAGE,
                        "schedule",
                        schedule_id,
                        ResourceScope(
                            header.tenant_id, header.organization_id, header.workspace_id
                        ),
                        header.owner_principal_id,
                        header.status,
                    )
                    if (
                        request.task.employee_id,
                        request.task.workspace_id,
                        request.task.business_key,
                    ) != (header.employee_id, header.workspace_id, header.business_key):
                        raise InvalidMutation(
                            "A revision must preserve its actual employee and business scope"
                        )
                    service_id = header.service_principal_id
                    selection_status = header.status
                return await self._select(
                    subject, request, schedule_id, key, service_id, selection_status
                )
        except TimeoutError as error:
            raise FormalTaskUnavailable(
                "Formal Schedule outcome is unavailable; retry the same original request and key"
            ) from error

    async def _select(
        self,
        subject: AuthorizationSubject,
        request: CreateFormalScheduleRequest | ReviseFormalScheduleRequest,
        schedule_id: UUID | None,
        key: str,
        service_id: UUID,
        selection_status: str | None,
    ) -> FormalScheduleMutation:
        q = request.task
        await self.sources.platform.get_workspace(subject, q.workspace_id)
        target = await self.sources.store.target(subject.tenant_id, q.employee_id, q.workspace_id)
        if target is None:
            raise InvalidMutation("Schedule target is unavailable in its actual workspace")
        permissions = await self.sources.permissions(subject)
        self.sources.require(
            permissions,
            Action.SCHEDULE_MANAGE,
            "schedule",
            schedule_id,
            ResourceScope(subject.tenant_id, target.organization_id, q.workspace_id),
            target.owner_principal_id,
            selection_status,
        )
        source = await self.sources.store.source(subject.tenant_id, q)
        service_subject = replace(
            subject,
            principal_id=service_id,
            actor_type=ActorType.SERVICE,
            authentication_method=AuthenticationMethod.SERVICE_BEARER,
            source_fingerprint=f"formal-schedule:{schedule_id or q.employee_id}",
        )

        async def verify() -> FormalScheduleAuthority:
            return FormalScheduleAuthority(
                await self.sources.qualify_selection(
                    subject,
                    schedule_id,
                    q,
                    source,
                    Action.SCHEDULE_MANAGE,
                    selection_status=selection_status,
                ),
                await self.sources.qualify_selection(
                    service_subject, None, q, source, Action.TASK_CREATE
                ),
            )

        authority = await verify()
        return await self.store.save(subject, request, schedule_id, source, authority, key, verify)
