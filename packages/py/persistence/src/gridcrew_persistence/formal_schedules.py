"""Atomic formal Schedule configuration on the existing native-control transport."""

import hashlib
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4, uuid5

from gridcrew_application import (
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_application.formal_schedules import (
    FormalScheduleAuthority,
    FormalScheduleHeader,
    FormalScheduleMutation,
)
from gridcrew_application.formal_tasks import FormalTaskSource
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.formal_schedules import (
    CreateFormalScheduleRequest,
    FormalScheduleRevisionDocument,
    ReviseFormalScheduleRequest,
    formal_schedule_request_checksum,
)
from gridcrew_contracts.schedules import FormalScheduleTaskTemplate
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.assembly_candidates import lock_dependency_manifest
from gridcrew_persistence.assembly_models import EmployeeActivationEvent
from gridcrew_persistence.change_log import append_change, lock_idempotency
from gridcrew_persistence.employee_publications import lock_publication_iam
from gridcrew_persistence.formal_schedule_models import FormalScheduleRevisionBinding
from gridcrew_persistence.formal_schedule_sources import read_formal_schedule_revision
from gridcrew_persistence.formal_tasks import SqlFormalTasks
from gridcrew_persistence.models import (
    DigitalEmployee,
    EmployeeRelease,
    OutboxEvent,
    Principal,
    ScheduleBinding,
    ScheduleRevision,
    ServiceIdentity,
    TemporalDispatchRecord,
    TenantMembership,
    WorkspaceMembership,
)
from gridcrew_persistence.schedules import _SCHEDULE_COMMAND_NAMESPACE, _control_receipt, _digest


class SqlFormalSchedules:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], authorization: AuthorizationService
    ) -> None:
        self.sessions = sessions
        self.sources = SqlFormalTasks(sessions, authorization)

    async def header(self, tenant: UUID, schedule: UUID) -> FormalScheduleHeader | None:
        async with self.sessions() as session:
            row = (
                await session.execute(
                    select(ScheduleBinding, DigitalEmployee)
                    .join(
                        FormalScheduleRevisionBinding,
                        (FormalScheduleRevisionBinding.tenant_id == ScheduleBinding.tenant_id)
                        & (FormalScheduleRevisionBinding.schedule_id == ScheduleBinding.id)
                        & (
                            FormalScheduleRevisionBinding.revision
                            == ScheduleBinding.current_revision
                        ),
                    )
                    .join(
                        DigitalEmployee,
                        (DigitalEmployee.tenant_id == FormalScheduleRevisionBinding.tenant_id)
                        & (DigitalEmployee.id == FormalScheduleRevisionBinding.employee_id),
                    )
                    .where(ScheduleBinding.tenant_id == tenant, ScheduleBinding.id == schedule)
                )
            ).one_or_none()
            if row is None:
                return None
            binding, employee = row
            return FormalScheduleHeader(
                binding.id,
                tenant,
                binding.organization_id,
                binding.workspace_id,
                employee.id,
                employee.owner_principal_id,
                binding.service_principal_id,
                binding.business_key,
                binding.status,
                employee.status,
            )

    async def release_header(self, tenant: UUID, release: UUID, employee: UUID) -> tuple[UUID, str]:
        async with self.sessions() as session:
            row = (
                await session.execute(
                    select(DigitalEmployee.owner_principal_id, EmployeeRelease.status)
                    .join(
                        DigitalEmployee,
                        (DigitalEmployee.tenant_id == EmployeeRelease.tenant_id)
                        & (DigitalEmployee.id == EmployeeRelease.digital_employee_id),
                    )
                    .where(
                        EmployeeRelease.tenant_id == tenant,
                        EmployeeRelease.id == release,
                        EmployeeRelease.digital_employee_id == employee,
                    )
                )
            ).one_or_none()
            if row is None:
                raise ResourceNotFound("Formal Schedule original release header is unavailable")
            return row[0], row[1]

    async def _replay(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        checksum: str,
        key: str,
        schedule_id: UUID | None,
    ) -> FormalScheduleMutation | None:
        event = await session.scalar(
            select(OutboxEvent).where(
                OutboxEvent.tenant_id == subject.tenant_id,
                OutboxEvent.idempotency_key == key,
            )
        )
        if event is None:
            return None
        result = event.payload.get("result")
        if (
            event.aggregate_type != "schedule_binding"
            or event.actor_id != subject.principal_id
            or event.payload.get("request_digest") != checksum
            or not isinstance(result, dict)
            or (schedule_id is not None and event.aggregate_id != schedule_id)
        ):
            raise IdempotencyConflict("Schedule key already belongs to another original request")
        try:
            revision = result["revision"]
            command_id = UUID(str(result["command_id"]))
            if type(revision) is not int or revision < 1:
                raise ValueError("Invalid original revision")
        except (KeyError, TypeError, ValueError):
            raise IdempotencyConflict("Original Schedule result is not a formal revision") from None
        document = await read_formal_schedule_revision(
            session, subject.tenant_id, event.aggregate_id, revision
        )
        stored = await session.get(
            FormalScheduleRevisionBinding, (subject.tenant_id, event.aggregate_id, revision)
        )
        command = await session.scalar(
            select(TemporalDispatchRecord).where(
                TemporalDispatchRecord.tenant_id == subject.tenant_id,
                TemporalDispatchRecord.kind == "schedule_control",
                TemporalDispatchRecord.target_id == event.aggregate_id,
                TemporalDispatchRecord.command_id == command_id,
            )
        )
        if (
            stored is None
            or command is None
            or document.requested_by != subject.principal_id
            or stored.checksum != result.get("formal_revision_checksum")
            or document.command_id != command_id
            or (document.operation == "create") != (schedule_id is None)
        ):
            raise IdempotencyConflict("Schedule original binding and control result differ")
        return FormalScheduleMutation(document, stored.checksum, _control_receipt(command))

    async def replay(
        self, subject: AuthorizationSubject, checksum: str, key: str, schedule_id: UUID | None
    ) -> FormalScheduleMutation | None:
        async with self.sessions() as session:
            return await self._replay(session, subject, checksum, key, schedule_id)

    async def save(
        self,
        subject: AuthorizationSubject,
        request: CreateFormalScheduleRequest | ReviseFormalScheduleRequest,
        schedule_id: UUID | None,
        source: FormalTaskSource,
        authority: FormalScheduleAuthority,
        key: str,
        verify_current: Callable[[], Awaitable[FormalScheduleAuthority]],
    ) -> FormalScheduleMutation:
        q, e, c = request.task, source.employee, source.candidate
        context = authority.operator.context
        if (
            context.tenant_id,
            context.principal_id,
            context.actor_type,
            context.authentication_method,
        ) != (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        ):
            raise InvalidMutation("Schedule authority has another original operator")
        metadata = MutationMetadata(
            "schedule:manage",
            key,
            formal_schedule_request_checksum(request, schedule_id),
            tuple(
                sorted(set((*context.policy_versions, *authority.service.context.policy_versions)))
            ),
            q.reason,
        )
        try:
            async with self.sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await self._replay(
                    session, subject, metadata.request_digest, key, schedule_id
                )
                if replay is not None:
                    return replay
                await lock_publication_iam(session, subject.tenant_id, subject.principal_id)
                await lock_publication_iam(
                    session, subject.tenant_id, authority.service.context.principal_id
                )
                previous: list[TemporalDispatchRecord] = []
                operation: Literal["create", "revise"]
                if isinstance(request, CreateFormalScheduleRequest):
                    if schedule_id is not None:
                        raise InvalidMutation("New Schedule cannot replace an existing binding")
                    identity, revision, version = uuid4(), 1, 1
                    service_id, operation = request.service_principal_id, "create"
                    binding = None
                    temporal_id = f"gc-schedule-v1-{subject.tenant_id.hex}-{identity.hex}"
                else:
                    if schedule_id is None:
                        raise InvalidMutation("Revision requires its actual original Schedule")
                    binding = await session.scalar(
                        select(ScheduleBinding)
                        .where(
                            ScheduleBinding.tenant_id == subject.tenant_id,
                            ScheduleBinding.id == schedule_id,
                        )
                        .with_for_update()
                    )
                    if binding is None:
                        raise ResourceNotFound("Formal Schedule is unavailable")
                    original = await read_formal_schedule_revision(
                        session, subject.tenant_id, schedule_id, binding.current_revision
                    )
                    if (
                        binding.status == "deleted"
                        or binding.version != request.expected_version
                        or (original.employee_id, binding.workspace_id, binding.business_key)
                        != (q.employee_id, q.workspace_id, q.business_key)
                    ):
                        raise ResourceConflict(
                            "Schedule version, employee or business scope changed"
                        )
                    previous = list(
                        (
                            await session.scalars(
                                select(TemporalDispatchRecord).where(
                                    TemporalDispatchRecord.tenant_id == subject.tenant_id,
                                    TemporalDispatchRecord.kind == "schedule_control",
                                    TemporalDispatchRecord.target_id == schedule_id,
                                )
                            )
                        ).all()
                    )
                    if any(
                        v.status in {"pending", "leased", "outcome_unknown", "quarantined"}
                        for v in previous
                    ):
                        raise ResourceConflict("Previous Schedule control has unresolved outcome")
                    if not any(
                        v.payload.get("operation") == "create" and v.status == "acknowledged"
                        for v in previous
                    ):
                        raise ResourceConflict("Schedule has no native creation receipt")
                    highest = await session.scalar(
                        select(func.max(ScheduleRevision.revision)).where(
                            ScheduleRevision.tenant_id == subject.tenant_id,
                            ScheduleRevision.schedule_id == schedule_id,
                        )
                    )
                    identity, revision, version = (
                        schedule_id,
                        max(binding.current_revision, highest or 0) + 1,
                        binding.version,
                    )
                    service_id, operation, temporal_id = (
                        binding.service_principal_id,
                        "revise",
                        binding.temporal_schedule_id,
                    )
                if (
                    authority.service.context.principal_id != service_id
                    or authority.service.context.tenant_id != subject.tenant_id
                ):
                    raise InvalidMutation("Schedule has another original requester authority")
                service = await session.scalar(
                    select(ServiceIdentity.id)
                    .join(Principal, Principal.id == ServiceIdentity.principal_id)
                    .join(
                        TenantMembership,
                        (TenantMembership.principal_id == Principal.id)
                        & (TenantMembership.tenant_id == subject.tenant_id),
                    )
                    .join(
                        WorkspaceMembership,
                        (WorkspaceMembership.principal_id == Principal.id)
                        & (WorkspaceMembership.tenant_id == subject.tenant_id)
                        & (WorkspaceMembership.workspace_id == q.workspace_id),
                    )
                    .where(
                        ServiceIdentity.tenant_id == subject.tenant_id,
                        ServiceIdentity.principal_id == service_id,
                        ServiceIdentity.status == "active",
                        Principal.actor_type == "service",
                        Principal.status == "active",
                        TenantMembership.status == "active",
                        WorkspaceMembership.status == "active",
                    )
                )
                if service is None:
                    raise ResourceConflict(
                        "Schedule requester or its current scope membership is unavailable"
                    )
                if await self.sources._source(session, subject.tenant_id, q, locked=True) != source:
                    raise ResourceConflict("Schedule selected version or fixed inputs changed")
                await lock_dependency_manifest(
                    session, context, c.receipt.snapshot.dependency_manifest
                )
                await self.sources.activations._published(session, e, q.employee_release_id, c)
                activation = await session.scalar(
                    select(EmployeeActivationEvent).where(
                        EmployeeActivationEvent.tenant_id == subject.tenant_id,
                        EmployeeActivationEvent.employee_id == q.employee_id,
                        EmployeeActivationEvent.workspace_id == q.workspace_id,
                        EmployeeActivationEvent.revision == q.activation_revision,
                    )
                )
                if activation is None or activation.action not in {
                    "activate",
                    "rollout",
                    "rollback",
                }:
                    raise InvalidMutation("Schedule has no original positive activation")
                activation_receipt = await self.sources.activations._receipt(
                    session, subject.tenant_id, activation.operation_id
                )
                if not activation_receipt or not any(
                    t.after == source.activation for t in activation_receipt.transitions
                ):
                    raise InvalidMutation("Schedule activation has no full atomic receipt")
                if await verify_current() != authority:
                    raise ResourceConflict("Schedule authority changed during source selection")
                if await self.sources._source(session, subject.tenant_id, q, locked=True) != source:
                    raise ResourceConflict("Schedule source changed at the final commit fence")
                now = await session.scalar(text("SELECT clock_timestamp()"))
                if not isinstance(now, datetime) or now.tzinfo is None:
                    raise InvalidMutation("Schedule source binding requires aware database time")
                if c.publication_id is None:
                    raise InvalidMutation("Schedule original release has no actual publication")
                command_id = uuid5(_SCHEDULE_COMMAND_NAMESPACE, f"{subject.tenant_id}:{key}")
                doc = FormalScheduleRevisionDocument(
                    scope=AssetScopeContract(
                        tenant_id=subject.tenant_id,
                        organization_id=e.organization_id,
                        workspace_id=q.workspace_id,
                    ),
                    schedule_id=identity,
                    revision=revision,
                    operation=operation,
                    expected_version=request.expected_version
                    if isinstance(request, ReviseFormalScheduleRequest)
                    else None,
                    request=q,
                    spec=request.spec,
                    service_principal_id=service_id,
                    requested_by=subject.principal_id,
                    idempotency_key_checksum=hashlib.sha256(key.encode()).hexdigest(),
                    request_checksum=metadata.request_digest,
                    command_id=command_id,
                    employee_id=e.id,
                    employee_version=e.version,
                    execution_principal_id=e.principal_id,
                    owner_principal_id=e.owner_principal_id,
                    release_version=c.receipt.snapshot.release_version,
                    dependency_checksum=c.receipt.snapshot.dependency_checksum,
                    publication_id=c.publication_id,
                    activation_event_id=activation.id,
                    activation_operation_id=activation.operation_id,
                    created_at=now,
                )
                document = doc.model_dump(mode="json")
                pin_checksum = payload_checksum(document)
                spec = request.spec.model_dump(mode="json")
                template = FormalScheduleTaskTemplate.from_task(q).model_dump(mode="json")
                payload: dict[str, object] = {
                    "schema_version": 1,
                    "operation": operation,
                    "tenant_id": str(subject.tenant_id),
                    "schedule_id": str(identity),
                    "temporal_schedule_id": temporal_id,
                    "revision": binding.current_revision if binding else 1,
                    "organization_id": str(e.organization_id),
                    "workspace_id": str(q.workspace_id),
                    "employee_release_id": str(
                        binding.employee_release_id if binding else q.employee_release_id
                    ),
                    "service_principal_id": str(service_id),
                    "spec": spec,
                    "task_template": template,
                    "input_digest": _digest(template),
                    "formal_revision_checksum": pin_checksum,
                    "workflow_input_version": 2,
                    "actor_type": context.actor_type.value,
                    "authentication_method": context.authentication_method.value,
                    "correlation_id": context.correlation_id,
                    "trace_id": context.trace_id,
                }
                if binding is None:
                    payload["version"] = 1
                    session.add(
                        ScheduleBinding(
                            id=identity,
                            tenant_id=subject.tenant_id,
                            business_key=q.business_key,
                            organization_id=e.organization_id,
                            workspace_id=q.workspace_id,
                            temporal_schedule_id=temporal_id,
                            employee_release_id=q.employee_release_id,
                            service_principal_id=service_id,
                            status="paused",
                            current_revision=1,
                            version=1,
                            created_by=subject.principal_id,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                    await session.flush()
                else:
                    create = next(v for v in previous if v.payload.get("operation") == "create")
                    payload.update(
                        {
                            "expected_version": version,
                            "next_revision": revision,
                            "next_employee_release_id": str(q.employee_release_id),
                            "source_status": binding.status,
                            "target_status": binding.status,
                            "create_payload_hash": create.payload_hash,
                        }
                    )
                dispatch = TemporalDispatchRecord(
                    id=uuid4(),
                    tenant_id=subject.tenant_id,
                    kind="schedule_control",
                    target_id=identity,
                    command_id=command_id,
                    payload=payload,
                    payload_hash=_digest(payload),
                    actor_id=subject.principal_id,
                    expires_at=now + timedelta(hours=1),
                    status="pending",
                    attempt_count=0,
                    available_at=now,
                    temporal_request_id=str(command_id),
                    created_at=now,
                )
                session.add(
                    ScheduleRevision(
                        tenant_id=subject.tenant_id,
                        schedule_id=identity,
                        revision=revision,
                        spec=spec,
                        time_zone=request.spec.time_zone,
                        start_at=request.spec.start_at,
                        end_at=request.spec.end_at,
                        overlap_policy=request.spec.overlap_policy,
                        catchup_window_seconds=request.spec.catchup_window_seconds,
                        max_backfill_occurrences=request.spec.max_backfill_occurrences,
                        input_manifest=template,
                        input_digest=_digest(template),
                        created_by=subject.principal_id,
                        created_at=now,
                    )
                )
                await session.flush()
                session.add_all(
                    [
                        FormalScheduleRevisionBinding(
                            tenant_id=subject.tenant_id,
                            schedule_id=identity,
                            revision=revision,
                            employee_id=e.id,
                            workspace_id=q.workspace_id,
                            release_id=q.employee_release_id,
                            activation_revision=q.activation_revision,
                            service_principal_id=service_id,
                            request_checksum=metadata.request_digest,
                            document=document,
                            checksum=pin_checksum,
                            created_at=now,
                        ),
                        dispatch,
                    ]
                )
                await session.flush()
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="schedule_binding",
                    object_id=identity,
                    object_version=version,
                    result={
                        "id": str(identity),
                        "command_id": str(command_id),
                        "operation": operation,
                        "status": "pending",
                        "requested_version": version,
                        "revision": revision,
                        "formal_revision_checksum": pin_checksum,
                    },
                    before={"status": binding.status, "version": version} if binding else None,
                    organization_id=e.organization_id,
                    workspace_id=q.workspace_id,
                )
                await session.flush()
                trusted = await read_formal_schedule_revision(
                    session, subject.tenant_id, identity, revision
                )
                if trusted != doc:
                    raise InvalidMutation(
                        "Schedule source changed during atomic configuration write"
                    )
                return FormalScheduleMutation(doc, pin_checksum, _control_receipt(dispatch))
        except IntegrityError as error:
            raise ResourceConflict("Formal Schedule conflicts with persisted facts") from error
