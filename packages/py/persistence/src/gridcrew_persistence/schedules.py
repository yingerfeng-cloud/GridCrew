"""PostgreSQL Schedule configuration facts and fixed create-command transport."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from gridcrew_application import (
    ActorContext,
    InvalidCursor,
    InvalidMutation,
    MutationMetadata,
    Page,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_application.schedules import (
    ScheduleControlReceiptRecord,
    ScheduleOccurrenceRecord,
    ScheduleRecord,
)
from gridcrew_contracts import IntervalScheduleTiming, ScheduleSpecInput, ScheduleTaskTemplate
from gridcrew_contracts.schedules import (
    FormalScheduleTaskTemplate,
    ScheduleInputTemplate,
    parse_schedule_input_template,
)
from sqlalchemy import String, and_, case, cast, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.formal_schedule_sources import (
    read_formal_schedule_revision,
    require_current_schedule_source,
)
from gridcrew_persistence.formal_schedule_stops import (
    SupersededScheduleControl,
    control_superseded,
    stop_references,
)
from gridcrew_persistence.models import (
    DigitalEmployee,
    ScheduleBinding,
    ScheduleOccurrence,
    ScheduleRevision,
    ServiceIdentity,
    TemporalDispatchRecord,
)
from gridcrew_persistence.tasks import _resolve_creation_source

_SCHEDULE_COMMAND_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/m2/schedule-control-command/v1")


class SqlScheduleStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlScheduleStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def create_schedule(
        self,
        *,
        context: ActorContext,
        business_key: str,
        organization_id: UUID,
        workspace_id: UUID,
        employee_release_id: UUID,
        service_principal_id: UUID,
        spec: ScheduleSpecInput,
        task_template: ScheduleTaskTemplate,
        metadata: MutationMetadata,
    ) -> ScheduleRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "schedule_binding")
                if replay is not None:
                    binding = await session.scalar(
                        select(ScheduleBinding).where(
                            ScheduleBinding.tenant_id == context.tenant_id,
                            ScheduleBinding.id == UUID(str(replay["id"])),
                        )
                    )
                    if binding is None:
                        raise ResourceConflict("idempotent schedule result is missing")
                    return await _schedule_record(session, binding)
                source = await _resolve_creation_source(
                    session,
                    tenant_id=context.tenant_id,
                    workspace_id=workspace_id,
                    employee_release_id=employee_release_id,
                    artifact_id=task_template.artifact_id,
                    artifact_version=task_template.artifact_version,
                    for_update=True,
                )
                if (
                    source is None
                    or source.organization_id != organization_id
                    or source.artifact_checksum != task_template.expected_checksum
                ):
                    raise ResourceConflict("schedule source changed before commit")
                service_identity = await session.scalar(
                    select(ServiceIdentity.id).where(
                        ServiceIdentity.tenant_id == context.tenant_id,
                        ServiceIdentity.principal_id == service_principal_id,
                        ServiceIdentity.status == "active",
                    )
                )
                if service_identity is None:
                    raise ResourceConflict("schedule service identity changed before commit")
                now = datetime.now(UTC)
                schedule_id = uuid4()
                temporal_schedule_id = f"gc-schedule-v1-{context.tenant_id.hex}-{schedule_id.hex}"
                command_id = uuid5(
                    _SCHEDULE_COMMAND_NAMESPACE,
                    f"{context.tenant_id}:{metadata.idempotency_key}",
                )
                spec_payload = spec.model_dump(mode="json")
                task_payload = task_template.model_dump(mode="json")
                input_digest = _digest(task_payload)
                control_payload: dict[str, object] = {
                    "schema_version": 1,
                    "operation": "create",
                    "tenant_id": str(context.tenant_id),
                    "schedule_id": str(schedule_id),
                    "temporal_schedule_id": temporal_schedule_id,
                    "revision": 1,
                    "version": 1,
                    "organization_id": str(organization_id),
                    "workspace_id": str(workspace_id),
                    "employee_release_id": str(employee_release_id),
                    "service_principal_id": str(service_principal_id),
                    "spec": spec_payload,
                    "task_template": task_payload,
                    "input_digest": input_digest,
                    "correlation_id": context.correlation_id,
                    "trace_id": context.trace_id,
                }
                binding = ScheduleBinding(
                    id=schedule_id,
                    tenant_id=context.tenant_id,
                    business_key=business_key,
                    organization_id=organization_id,
                    workspace_id=workspace_id,
                    temporal_schedule_id=temporal_schedule_id,
                    employee_release_id=employee_release_id,
                    service_principal_id=service_principal_id,
                    status="paused",
                    current_revision=1,
                    version=1,
                    created_by=context.principal_id,
                )
                session.add_all(
                    [
                        binding,
                        ScheduleRevision(
                            tenant_id=context.tenant_id,
                            schedule_id=schedule_id,
                            revision=1,
                            spec=spec_payload,
                            time_zone=spec.time_zone,
                            start_at=spec.start_at,
                            end_at=spec.end_at,
                            overlap_policy=spec.overlap_policy,
                            catchup_window_seconds=spec.catchup_window_seconds,
                            max_backfill_occurrences=spec.max_backfill_occurrences,
                            input_manifest=task_payload,
                            input_digest=input_digest,
                            created_by=context.principal_id,
                        ),
                        TemporalDispatchRecord(
                            id=uuid4(),
                            tenant_id=context.tenant_id,
                            kind="schedule_control",
                            target_id=schedule_id,
                            command_id=command_id,
                            payload=control_payload,
                            payload_hash=_digest(control_payload),
                            actor_id=context.principal_id,
                            expires_at=now + timedelta(hours=1),
                            status="pending",
                            attempt_count=0,
                            available_at=now,
                            temporal_request_id=str(command_id),
                        ),
                    ]
                )
                await session.flush()
                record = await _schedule_record(session, binding)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="schedule_binding",
                    object_id=schedule_id,
                    object_version=1,
                    result={
                        "id": str(schedule_id),
                        "status": "paused",
                        "version": 1,
                        "revision": 1,
                        "temporal_schedule_id": temporal_schedule_id,
                    },
                    before=None,
                    organization_id=organization_id,
                    workspace_id=workspace_id,
                )
                return record
        except IntegrityError as error:
            raise ResourceConflict("schedule conflicts with persisted facts") from error

    async def get_schedule(self, tenant_id: UUID, schedule_id: UUID) -> ScheduleRecord | None:
        async with self._session_factory() as session:
            binding = await session.scalar(
                select(ScheduleBinding).where(
                    ScheduleBinding.tenant_id == tenant_id,
                    ScheduleBinding.id == schedule_id,
                )
            )
            return await _schedule_record(session, binding) if binding is not None else None

    async def list_schedules(self, tenant_id: UUID) -> tuple[ScheduleRecord, ...]:
        async with self._session_factory() as session:
            bindings = (
                await session.scalars(
                    select(ScheduleBinding)
                    .where(ScheduleBinding.tenant_id == tenant_id)
                    .order_by(ScheduleBinding.business_key, ScheduleBinding.id)
                )
            ).all()
            return tuple([await _schedule_record(session, item) for item in bindings])

    async def list_occurrences(
        self,
        tenant_id: UUID,
        schedule_id: UUID,
        *,
        limit: int,
        cursor: str | None,
    ) -> Page[ScheduleOccurrenceRecord]:
        if not 1 <= limit <= 100:
            raise InvalidCursor("limit must be between 1 and 100")
        async with self._session_factory() as session:
            filters = (
                ScheduleOccurrence.tenant_id == tenant_id,
                ScheduleOccurrence.schedule_id == schedule_id,
            )
            total = await session.scalar(
                select(func.count()).select_from(ScheduleOccurrence).where(*filters)
            )
            query = select(ScheduleOccurrence).where(*filters)
            if cursor is not None:
                try:
                    padding = "=" * (-len(cursor) % 4)
                    raw = base64.b64decode(cursor + padding, altchars=b"-_", validate=True)
                    if len(raw) != 16:
                        raise ValueError("wrong cursor length")
                    cursor_id = UUID(bytes=raw)
                except (ValueError, TypeError) as error:
                    raise InvalidCursor("cursor is invalid") from error
                prior = await session.scalar(
                    select(ScheduleOccurrence).where(*filters, ScheduleOccurrence.id == cursor_id)
                )
                if prior is None:
                    raise InvalidCursor("cursor is invalid for this Schedule")
                query = query.where(
                    or_(
                        ScheduleOccurrence.created_at < prior.created_at,
                        and_(
                            ScheduleOccurrence.created_at == prior.created_at,
                            ScheduleOccurrence.id < prior.id,
                        ),
                    )
                )
            rows = (
                await session.scalars(
                    query.order_by(
                        ScheduleOccurrence.created_at.desc(), ScheduleOccurrence.id.desc()
                    ).limit(limit + 1)
                )
            ).all()
            items = rows[:limit]
            next_cursor = (
                base64.urlsafe_b64encode(items[-1].id.bytes).rstrip(b"=").decode()
                if len(rows) > limit
                else None
            )
            return Page(
                items=tuple(_occurrence_record(item) for item in items),
                total=total or 0,
                next_cursor=next_cursor,
            )

    async def enqueue_state_control(
        self,
        *,
        context: ActorContext,
        schedule_id: UUID,
        operation: str,
        expected_version: int,
        metadata: MutationMetadata,
    ) -> ScheduleControlReceiptRecord:
        transitions = {
            "enable": ("paused", "enabled"),
            "pause": ("enabled", "paused"),
            "resume": ("paused", "enabled"),
            "delete": (None, "deleted"),
        }
        if operation not in transitions:
            raise InvalidMutation("unsupported Schedule state transition")
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "schedule_binding")
                if replay is not None:
                    replay_command_id = UUID(str(replay["command_id"]))
                    dispatch = await session.scalar(
                        select(TemporalDispatchRecord).where(
                            TemporalDispatchRecord.tenant_id == context.tenant_id,
                            TemporalDispatchRecord.kind == "schedule_control",
                            TemporalDispatchRecord.target_id == schedule_id,
                            TemporalDispatchRecord.command_id == replay_command_id,
                        )
                    )
                    if dispatch is None:
                        raise ResourceConflict("idempotent Schedule receipt is missing")
                    return _control_receipt(dispatch)
                binding = await session.scalar(
                    select(ScheduleBinding)
                    .where(
                        ScheduleBinding.tenant_id == context.tenant_id,
                        ScheduleBinding.id == schedule_id,
                    )
                    .with_for_update()
                )
                if binding is None:
                    raise ResourceNotFound("schedule not found")
                if binding.version != expected_version:
                    raise ResourceConflict("schedule version changed")
                previous = (
                    await session.scalars(
                        select(TemporalDispatchRecord)
                        .where(
                            TemporalDispatchRecord.tenant_id == context.tenant_id,
                            TemporalDispatchRecord.kind == "schedule_control",
                            TemporalDispatchRecord.target_id == schedule_id,
                        )
                        .order_by(
                            TemporalDispatchRecord.created_at.desc(),
                            TemporalDispatchRecord.id.desc(),
                        )
                    )
                ).all()
                create_dispatch = next(
                    (item for item in previous if item.payload.get("operation") == "create"),
                    None,
                )
                formal_stop = (
                    create_dispatch is not None
                    and create_dispatch.payload.get("workflow_input_version") == 2
                    and operation in {"pause", "delete"}
                )
                unresolved = [
                    item
                    for item in previous
                    if item.status in {"pending", "leased", "outcome_unknown", "quarantined"}
                ]
                if (
                    not previous
                    or (not formal_stop and unresolved)
                    or (
                        formal_stop
                        and any(
                            item.payload.get("operation") == "delete"
                            or (operation == "pause" and item.payload.get("operation") == "pause")
                            for item in unresolved
                        )
                    )
                ):
                    raise ResourceConflict("previous Schedule control has unresolved outcome")
                source_status, target_status = transitions[operation]
                if formal_stop and operation == "pause":
                    source_status = None
                if binding.status == "deleted" or (
                    source_status is not None and binding.status != source_status
                ):
                    raise ResourceConflict("schedule state transition is not allowed")
                if operation == "delete" and binding.status not in {"paused", "enabled"}:
                    raise ResourceConflict("schedule cannot be deleted from this state")
                if create_dispatch is None or create_dispatch.status != "acknowledged":
                    raise ResourceConflict("Schedule creation receipt is missing")
                now = datetime.now(UTC)
                command_id = uuid5(
                    _SCHEDULE_COMMAND_NAMESPACE,
                    f"{context.tenant_id}:{metadata.idempotency_key}",
                )
                payload: dict[str, object] = {
                    "schema_version": 1,
                    "operation": operation,
                    "tenant_id": str(context.tenant_id),
                    "schedule_id": str(schedule_id),
                    "temporal_schedule_id": binding.temporal_schedule_id,
                    "organization_id": str(binding.organization_id),
                    "workspace_id": str(binding.workspace_id),
                    "employee_release_id": str(binding.employee_release_id),
                    "service_principal_id": str(binding.service_principal_id),
                    "actor_type": context.actor_type.value,
                    "authentication_method": context.authentication_method.value,
                    "expected_version": expected_version,
                    "revision": binding.current_revision,
                    "source_status": binding.status,
                    "target_status": target_status,
                    "create_payload_hash": create_dispatch.payload_hash,
                    "correlation_id": context.correlation_id,
                    "trace_id": context.trace_id,
                }
                if create_dispatch.payload.get("workflow_input_version") == 2:
                    payload["workflow_input_version"] = 2
                    if formal_stop:
                        payload["stop_fence_version"] = 1
                        payload["superseded_controls"] = [
                            {"command_id": str(item.command_id), "payload_hash": item.payload_hash}
                            for item in unresolved
                        ]
                    elif operation in {"enable", "resume"}:
                        payload["native_receipt_version"] = 1
                dispatch = TemporalDispatchRecord(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    kind="schedule_control",
                    target_id=schedule_id,
                    command_id=command_id,
                    payload=payload,
                    payload_hash=_digest(payload),
                    actor_id=context.principal_id,
                    expires_at=now + timedelta(hours=1),
                    status="pending",
                    attempt_count=0,
                    available_at=now,
                    temporal_request_id=str(command_id),
                )
                session.add(dispatch)
                await session.flush()
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="schedule_binding",
                    object_id=schedule_id,
                    object_version=binding.version,
                    result={
                        "id": str(schedule_id),
                        "command_id": str(command_id),
                        "operation": operation,
                        "status": "pending",
                        "requested_version": expected_version,
                    },
                    before={"status": binding.status, "version": binding.version},
                    organization_id=binding.organization_id,
                    workspace_id=binding.workspace_id,
                )
                return _control_receipt(dispatch)
        except IntegrityError as error:
            raise ResourceConflict("Schedule control conflicts with persisted facts") from error

    async def get_control_receipt(
        self, tenant_id: UUID, schedule_id: UUID, command_id: UUID
    ) -> ScheduleControlReceiptRecord | None:
        async with self._session_factory() as session:
            dispatch = await session.scalar(
                select(TemporalDispatchRecord).where(
                    TemporalDispatchRecord.tenant_id == tenant_id,
                    TemporalDispatchRecord.kind == "schedule_control",
                    TemporalDispatchRecord.target_id == schedule_id,
                    TemporalDispatchRecord.command_id == command_id,
                )
            )
            return _control_receipt(dispatch) if dispatch is not None else None

    async def enqueue_revision(
        self,
        *,
        context: ActorContext,
        schedule_id: UUID,
        expected_version: int,
        spec: ScheduleSpecInput,
        task_template: ScheduleTaskTemplate,
        metadata: MutationMetadata,
    ) -> ScheduleControlReceiptRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "schedule_binding")
                if replay is not None:
                    dispatch = await session.scalar(
                        select(TemporalDispatchRecord).where(
                            TemporalDispatchRecord.tenant_id == context.tenant_id,
                            TemporalDispatchRecord.kind == "schedule_control",
                            TemporalDispatchRecord.target_id == schedule_id,
                            TemporalDispatchRecord.command_id == UUID(str(replay["command_id"])),
                        )
                    )
                    if dispatch is None:
                        raise ResourceConflict("idempotent Schedule revision receipt is missing")
                    return _control_receipt(dispatch)
                binding = await session.scalar(
                    select(ScheduleBinding)
                    .where(
                        ScheduleBinding.tenant_id == context.tenant_id,
                        ScheduleBinding.id == schedule_id,
                    )
                    .with_for_update()
                )
                if binding is None:
                    raise ResourceNotFound("schedule not found")
                if binding.version != expected_version or binding.status == "deleted":
                    raise ResourceConflict("schedule version or state changed")
                previous = (
                    await session.scalars(
                        select(TemporalDispatchRecord).where(
                            TemporalDispatchRecord.tenant_id == context.tenant_id,
                            TemporalDispatchRecord.kind == "schedule_control",
                            TemporalDispatchRecord.target_id == schedule_id,
                        )
                    )
                ).all()
                if not previous or any(
                    item.status in {"pending", "leased", "outcome_unknown", "quarantined"}
                    for item in previous
                ):
                    raise ResourceConflict("previous Schedule control has unresolved outcome")
                create = next(
                    (item for item in previous if item.payload.get("operation") == "create"),
                    None,
                )
                if create is None or create.status != "acknowledged":
                    raise ResourceConflict("Schedule creation receipt is missing")
                source = await _resolve_creation_source(
                    session,
                    tenant_id=context.tenant_id,
                    workspace_id=binding.workspace_id,
                    employee_release_id=binding.employee_release_id,
                    artifact_id=task_template.artifact_id,
                    artifact_version=task_template.artifact_version,
                    for_update=True,
                )
                if (
                    source is None
                    or source.organization_id != binding.organization_id
                    or source.artifact_checksum != task_template.expected_checksum
                    or source.release_status != "executable"
                ):
                    raise ResourceConflict("Schedule revision source changed before commit")
                service_identity = await session.scalar(
                    select(ServiceIdentity.id).where(
                        ServiceIdentity.tenant_id == context.tenant_id,
                        ServiceIdentity.principal_id == binding.service_principal_id,
                        ServiceIdentity.status == "active",
                    )
                )
                if service_identity is None:
                    raise ResourceConflict("Schedule service identity changed before commit")
                highest_revision = await session.scalar(
                    select(func.max(ScheduleRevision.revision)).where(
                        ScheduleRevision.tenant_id == context.tenant_id,
                        ScheduleRevision.schedule_id == schedule_id,
                    )
                )
                revision_number = max(binding.current_revision, highest_revision or 0) + 1
                spec_payload = spec.model_dump(mode="json")
                task_payload = task_template.model_dump(mode="json")
                input_digest = _digest(task_payload)
                command_id = uuid5(
                    _SCHEDULE_COMMAND_NAMESPACE,
                    f"{context.tenant_id}:{metadata.idempotency_key}",
                )
                now = datetime.now(UTC)
                payload: dict[str, object] = {
                    "schema_version": 1,
                    "operation": "revise",
                    "tenant_id": str(context.tenant_id),
                    "schedule_id": str(schedule_id),
                    "temporal_schedule_id": binding.temporal_schedule_id,
                    "organization_id": str(binding.organization_id),
                    "workspace_id": str(binding.workspace_id),
                    "employee_release_id": str(binding.employee_release_id),
                    "service_principal_id": str(binding.service_principal_id),
                    "actor_type": context.actor_type.value,
                    "authentication_method": context.authentication_method.value,
                    "expected_version": expected_version,
                    "revision": binding.current_revision,
                    "next_revision": revision_number,
                    "source_status": binding.status,
                    "target_status": binding.status,
                    "spec": spec_payload,
                    "task_template": task_payload,
                    "input_digest": input_digest,
                    "create_payload_hash": create.payload_hash,
                    "correlation_id": context.correlation_id,
                    "trace_id": context.trace_id,
                }
                dispatch = TemporalDispatchRecord(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    kind="schedule_control",
                    target_id=schedule_id,
                    command_id=command_id,
                    payload=payload,
                    payload_hash=_digest(payload),
                    actor_id=context.principal_id,
                    expires_at=now + timedelta(hours=1),
                    status="pending",
                    attempt_count=0,
                    available_at=now,
                    temporal_request_id=str(command_id),
                )
                session.add_all(
                    [
                        ScheduleRevision(
                            tenant_id=context.tenant_id,
                            schedule_id=schedule_id,
                            revision=revision_number,
                            spec=spec_payload,
                            time_zone=spec.time_zone,
                            start_at=spec.start_at,
                            end_at=spec.end_at,
                            overlap_policy=spec.overlap_policy,
                            catchup_window_seconds=spec.catchup_window_seconds,
                            max_backfill_occurrences=spec.max_backfill_occurrences,
                            input_manifest=task_payload,
                            input_digest=input_digest,
                            created_by=context.principal_id,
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
                    object_id=schedule_id,
                    object_version=binding.version,
                    result={
                        "id": str(schedule_id),
                        "command_id": str(command_id),
                        "operation": "revise",
                        "status": "pending",
                        "requested_version": expected_version,
                        "next_revision": revision_number,
                    },
                    before={"status": binding.status, "version": binding.version},
                    organization_id=binding.organization_id,
                    workspace_id=binding.workspace_id,
                )
                return _control_receipt(dispatch)
        except IntegrityError as error:
            raise ResourceConflict("Schedule revision conflicts with persisted facts") from error

    async def enqueue_trigger(
        self,
        *,
        context: ActorContext,
        schedule_id: UUID,
        expected_version: int,
        metadata: MutationMetadata,
    ) -> ScheduleControlReceiptRecord:
        return await self._enqueue_occurrence_control(
            context=context,
            schedule_id=schedule_id,
            expected_version=expected_version,
            metadata=metadata,
            operation="trigger",
        )

    async def enqueue_backfill(
        self,
        *,
        context: ActorContext,
        schedule_id: UUID,
        expected_version: int,
        start_at: datetime,
        end_at: datetime,
        metadata: MutationMetadata,
    ) -> ScheduleControlReceiptRecord:
        return await self._enqueue_occurrence_control(
            context=context,
            schedule_id=schedule_id,
            expected_version=expected_version,
            metadata=metadata,
            operation="backfill",
            start_at=start_at,
            end_at=end_at,
        )

    async def _enqueue_occurrence_control(
        self,
        *,
        context: ActorContext,
        schedule_id: UUID,
        expected_version: int,
        metadata: MutationMetadata,
        operation: str,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> ScheduleControlReceiptRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "schedule_binding")
                if replay is not None:
                    dispatch = await session.scalar(
                        select(TemporalDispatchRecord).where(
                            TemporalDispatchRecord.tenant_id == context.tenant_id,
                            TemporalDispatchRecord.kind == "schedule_control",
                            TemporalDispatchRecord.target_id == schedule_id,
                            TemporalDispatchRecord.command_id == UUID(str(replay["command_id"])),
                        )
                    )
                    if dispatch is None:
                        raise ResourceConflict("idempotent Schedule occurrence receipt is missing")
                    return _control_receipt(dispatch)
                binding = await session.scalar(
                    select(ScheduleBinding)
                    .where(
                        ScheduleBinding.tenant_id == context.tenant_id,
                        ScheduleBinding.id == schedule_id,
                    )
                    .with_for_update()
                )
                if binding is None:
                    raise ResourceNotFound("schedule not found")
                if binding.version != expected_version or binding.status == "deleted":
                    raise ResourceConflict("schedule version or state changed")
                previous = (
                    await session.scalars(
                        select(TemporalDispatchRecord).where(
                            TemporalDispatchRecord.tenant_id == context.tenant_id,
                            TemporalDispatchRecord.kind == "schedule_control",
                            TemporalDispatchRecord.target_id == schedule_id,
                        )
                    )
                ).all()
                if not previous or any(
                    item.status in {"pending", "leased", "outcome_unknown", "quarantined"}
                    for item in previous
                ):
                    raise ResourceConflict("previous Schedule control has unresolved outcome")
                create = next(
                    (item for item in previous if item.payload.get("operation") == "create"),
                    None,
                )
                if create is None or create.status != "acknowledged":
                    raise ResourceConflict("Schedule creation receipt is missing")
                revision = await session.scalar(
                    select(ScheduleRevision).where(
                        ScheduleRevision.tenant_id == context.tenant_id,
                        ScheduleRevision.schedule_id == schedule_id,
                        ScheduleRevision.revision == binding.current_revision,
                    )
                )
                if revision is None:
                    raise ResourceConflict("Schedule revision is missing")
                spec = ScheduleSpecInput.model_validate(revision.spec)
                if operation == "backfill":
                    now = datetime.now(UTC)
                    if (
                        start_at is None
                        or end_at is None
                        or start_at.tzinfo is None
                        or end_at.tzinfo is None
                        or end_at <= start_at
                        or end_at > now
                        or end_at - start_at > timedelta(days=31)
                        or spec.max_backfill_occurrences == 0
                    ):
                        raise InvalidMutation("backfill window or configured limit is invalid")
                template = parse_schedule_input_template(revision.input_manifest)
                if isinstance(template, FormalScheduleTaskTemplate):
                    await require_current_schedule_source(
                        session, context.tenant_id, binding.id, binding.current_revision
                    )
                else:
                    source = await _resolve_creation_source(
                        session,
                        tenant_id=context.tenant_id,
                        workspace_id=binding.workspace_id,
                        employee_release_id=binding.employee_release_id,
                        artifact_id=template.artifact_id,
                        artifact_version=template.artifact_version,
                        for_update=True,
                    )
                    if (
                        source is None
                        or source.organization_id != binding.organization_id
                        or source.artifact_checksum != template.expected_checksum
                        or source.release_status != "executable"
                    ):
                        raise ResourceConflict("Schedule trigger source changed before commit")
                identity = await session.scalar(
                    select(ServiceIdentity.id).where(
                        ServiceIdentity.tenant_id == context.tenant_id,
                        ServiceIdentity.principal_id == binding.service_principal_id,
                        ServiceIdentity.status == "active",
                    )
                )
                if identity is None:
                    raise ResourceConflict("Schedule service identity changed before commit")
                now = datetime.now(UTC)
                nominal_at = None
                if operation == "trigger":
                    nominal_at = now.replace(microsecond=0)
                    for item in previous:
                        if item.payload.get("operation") != "trigger":
                            continue
                        raw_time = item.payload.get("nominal_at")
                        if not isinstance(raw_time, str):
                            raise ResourceConflict("previous manual trigger identity is invalid")
                        try:
                            previous_time = datetime.fromisoformat(raw_time)
                        except ValueError as error:
                            raise ResourceConflict(
                                "previous manual trigger time is invalid"
                            ) from error
                        if previous_time.tzinfo is None:
                            raise ResourceConflict(
                                "previous manual trigger time is not timezone-aware"
                            )
                        if nominal_at <= previous_time:
                            nominal_at = previous_time.astimezone(UTC).replace(
                                microsecond=0
                            ) + timedelta(seconds=1)
                    while _is_automatic_slot(spec, nominal_at):
                        nominal_at += timedelta(seconds=1)
                    if nominal_at - now > timedelta(minutes=5):
                        raise InvalidMutation("too many manual occurrences in five minutes")
                command_id = uuid5(
                    _SCHEDULE_COMMAND_NAMESPACE,
                    f"{context.tenant_id}:{metadata.idempotency_key}",
                )
                payload: dict[str, object] = {
                    "schema_version": 1,
                    "operation": operation,
                    "tenant_id": str(context.tenant_id),
                    "schedule_id": str(schedule_id),
                    "temporal_schedule_id": binding.temporal_schedule_id,
                    "organization_id": str(binding.organization_id),
                    "workspace_id": str(binding.workspace_id),
                    "employee_release_id": str(binding.employee_release_id),
                    "service_principal_id": str(binding.service_principal_id),
                    "actor_type": context.actor_type.value,
                    "authentication_method": context.authentication_method.value,
                    "expected_version": expected_version,
                    "revision": binding.current_revision,
                    "source_status": binding.status,
                    "target_status": binding.status,
                    "nominal_at": (
                        nominal_at.isoformat(timespec="microseconds")
                        if nominal_at is not None
                        else None
                    ),
                    "start_at": start_at.astimezone(UTC).isoformat() if start_at else None,
                    "end_at": end_at.astimezone(UTC).isoformat() if end_at else None,
                    "max_backfill_occurrences": spec.max_backfill_occurrences,
                    "create_payload_hash": create.payload_hash,
                    "correlation_id": context.correlation_id,
                    "trace_id": context.trace_id,
                }
                if isinstance(template, FormalScheduleTaskTemplate):
                    payload["workflow_input_version"] = 2
                    payload["native_receipt_version"] = 1
                dispatch = TemporalDispatchRecord(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    kind="schedule_control",
                    target_id=schedule_id,
                    command_id=command_id,
                    payload=payload,
                    payload_hash=_digest(payload),
                    actor_id=context.principal_id,
                    expires_at=now + timedelta(hours=1),
                    status="pending",
                    attempt_count=0,
                    available_at=now,
                    temporal_request_id=str(command_id),
                )
                session.add(dispatch)
                await session.flush()
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="schedule_binding",
                    object_id=schedule_id,
                    object_version=binding.version,
                    result={
                        "id": str(schedule_id),
                        "command_id": str(command_id),
                        "operation": operation,
                        "status": "pending",
                        "requested_version": expected_version,
                        "nominal_at": (
                            nominal_at.isoformat(timespec="microseconds")
                            if nominal_at is not None
                            else None
                        ),
                        "start_at": start_at.isoformat() if start_at else None,
                        "end_at": end_at.isoformat() if end_at else None,
                    },
                    before={"status": binding.status, "version": binding.version},
                    organization_id=binding.organization_id,
                    workspace_id=binding.workspace_id,
                )
                return _control_receipt(dispatch)
        except IntegrityError as error:
            raise ResourceConflict(
                "Schedule occurrence control conflicts with persisted facts"
            ) from error

    async def get_manual_trigger(
        self, tenant_id: UUID, schedule_id: UUID, scheduled_at: datetime, revision: int
    ) -> UUID | None:
        nominal = scheduled_at.astimezone(UTC).isoformat(timespec="microseconds")
        async with self._session_factory() as session:
            rows = (
                await session.scalars(
                    select(TemporalDispatchRecord).where(
                        TemporalDispatchRecord.tenant_id == tenant_id,
                        TemporalDispatchRecord.kind == "schedule_control",
                        TemporalDispatchRecord.target_id == schedule_id,
                        TemporalDispatchRecord.payload["operation"].astext == "trigger",
                        TemporalDispatchRecord.payload["nominal_at"].astext == nominal,
                        TemporalDispatchRecord.status.in_(
                            ("leased", "acknowledged", "outcome_unknown")
                        ),
                    )
                )
            ).all()
            if len(rows) > 1:
                raise ResourceConflict("multiple manual trigger commands share one occurrence")
            if not rows:
                return None
            row = rows[0]
            if row.payload_hash != _digest(row.payload) or row.payload.get("revision") != revision:
                raise ResourceConflict("manual trigger command identity is invalid")
            return row.command_id

    async def is_backfill_occurrence(
        self, tenant_id: UUID, schedule_id: UUID, scheduled_at: datetime, revision: int
    ) -> bool:
        nominal = scheduled_at.astimezone(UTC)
        async with self._session_factory() as session:
            rows = (
                await session.scalars(
                    select(TemporalDispatchRecord).where(
                        TemporalDispatchRecord.tenant_id == tenant_id,
                        TemporalDispatchRecord.kind == "schedule_control",
                        TemporalDispatchRecord.target_id == schedule_id,
                        TemporalDispatchRecord.payload["operation"].astext == "backfill",
                        TemporalDispatchRecord.status.in_(
                            ("leased", "acknowledged", "outcome_unknown")
                        ),
                    )
                )
            ).all()
            for row in rows:
                if row.payload_hash != _digest(row.payload):
                    raise ResourceConflict("backfill command identity is invalid")
                if row.payload.get("revision") != revision:
                    continue
                try:
                    start = datetime.fromisoformat(str(row.payload["start_at"]))
                    end = datetime.fromisoformat(str(row.payload["end_at"]))
                except (KeyError, ValueError) as error:
                    raise ResourceConflict("backfill command window is invalid") from error
                if start.tzinfo is None or end.tzinfo is None:
                    raise ResourceConflict("backfill command window is not timezone-aware")
                if start <= nominal <= end:
                    return True
            return False

    async def get_revision_template(
        self, tenant_id: UUID, schedule_id: UUID, revision: int
    ) -> ScheduleInputTemplate | None:
        async with self._session_factory() as session:
            row = await session.scalar(
                select(ScheduleRevision).where(
                    ScheduleRevision.tenant_id == tenant_id,
                    ScheduleRevision.schedule_id == schedule_id,
                    ScheduleRevision.revision == revision,
                )
            )
            if row is None:
                return None
            template = parse_schedule_input_template(row.input_manifest)
            if isinstance(template, FormalScheduleTaskTemplate):
                from gridcrew_persistence.formal_schedule_sources import (
                    read_formal_schedule_revision,
                )

                await read_formal_schedule_revision(session, tenant_id, schedule_id, revision)
            return template

    async def link_occurrence(
        self,
        *,
        tenant_id: UUID,
        schedule_id: UUID,
        occurrence_key: str,
        scheduled_at: datetime,
        trigger_kind: str,
        task_id: UUID,
        workflow_id: str,
        run_id: str,
    ) -> UUID:
        """Bind one logical occurrence to its idempotently created Task."""
        async with self._session_factory() as session, session.begin():
            await session.execute(
                insert(ScheduleOccurrence)
                .values(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    schedule_id=schedule_id,
                    occurrence_key=occurrence_key,
                    scheduled_at=scheduled_at,
                    trigger_kind=trigger_kind,
                    task_id=task_id,
                    workflow_id=workflow_id,
                    run_id=run_id,
                    result="task_created",
                )
                .on_conflict_do_nothing(
                    index_elements=["tenant_id", "schedule_id", "occurrence_key"]
                )
            )
            existing = await session.scalar(
                select(ScheduleOccurrence).where(
                    ScheduleOccurrence.tenant_id == tenant_id,
                    ScheduleOccurrence.schedule_id == schedule_id,
                    ScheduleOccurrence.occurrence_key == occurrence_key,
                )
            )
            if (
                existing is None
                or existing.task_id != task_id
                or existing.scheduled_at != scheduled_at
            ):
                raise ResourceConflict("Schedule occurrence does not match its original Task")
            return existing.task_id

    async def get_occurrence_task(
        self, tenant_id: UUID, schedule_id: UUID, occurrence_key: str
    ) -> UUID | None:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(ScheduleOccurrence.task_id).where(
                    ScheduleOccurrence.tenant_id == tenant_id,
                    ScheduleOccurrence.schedule_id == schedule_id,
                    ScheduleOccurrence.occurrence_key == occurrence_key,
                )
            )
            return value

    async def record_occurrence_result(
        self,
        *,
        tenant_id: UUID,
        schedule_id: UUID,
        occurrence_key: str,
        task_id: UUID,
        result: str,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            occurrence = await session.scalar(
                select(ScheduleOccurrence)
                .where(
                    ScheduleOccurrence.tenant_id == tenant_id,
                    ScheduleOccurrence.schedule_id == schedule_id,
                    ScheduleOccurrence.occurrence_key == occurrence_key,
                )
                .with_for_update()
            )
            if occurrence is None or occurrence.task_id != task_id:
                raise ResourceConflict("Schedule occurrence Task is missing or changed")
            if occurrence.result not in {"task_created", result}:
                raise ResourceConflict("Schedule occurrence terminal result cannot change")
            occurrence.result = result


async def _schedule_record(session: AsyncSession, binding: ScheduleBinding) -> ScheduleRecord:
    revision = await session.scalar(
        select(ScheduleRevision).where(
            ScheduleRevision.tenant_id == binding.tenant_id,
            ScheduleRevision.schedule_id == binding.id,
            ScheduleRevision.revision == binding.current_revision,
        )
    )
    if revision is None:
        raise ResourceConflict("schedule revision is missing")
    dispatch = await session.scalar(
        select(TemporalDispatchRecord)
        .where(
            TemporalDispatchRecord.tenant_id == binding.tenant_id,
            TemporalDispatchRecord.kind == "schedule_control",
            TemporalDispatchRecord.target_id == binding.id,
        )
        .order_by(TemporalDispatchRecord.created_at.desc(), TemporalDispatchRecord.id.desc())
    )
    if dispatch is None:
        raise ResourceConflict("schedule control receipt is missing")
    create = await session.scalar(
        select(TemporalDispatchRecord).where(
            TemporalDispatchRecord.tenant_id == binding.tenant_id,
            TemporalDispatchRecord.kind == "schedule_control",
            TemporalDispatchRecord.target_id == binding.id,
            TemporalDispatchRecord.payload["operation"].astext == "create",
        )
    )
    if create is None:
        raise ResourceConflict("schedule creation command is missing")
    sync_status = {
        "outcome_unknown": "unknown",
        "quarantined": "drifted",
    }.get(dispatch.status, "pending" if dispatch.status in {"pending", "leased"} else "current")
    if dispatch.status == "rejected" and dispatch.payload.get("operation") == "create":
        sync_status = "drifted"
    template = parse_schedule_input_template(revision.input_manifest)
    owner = None
    if isinstance(template, FormalScheduleTaskTemplate):
        from gridcrew_persistence.formal_schedule_sources import read_formal_schedule_revision

        original = await read_formal_schedule_revision(
            session, binding.tenant_id, binding.id, binding.current_revision
        )
        owner = await session.scalar(
            select(DigitalEmployee.owner_principal_id).where(
                DigitalEmployee.tenant_id == binding.tenant_id,
                DigitalEmployee.id == original.employee_id,
            )
        )
    return ScheduleRecord(
        id=binding.id,
        tenant_id=binding.tenant_id,
        business_key=binding.business_key,
        organization_id=binding.organization_id,
        workspace_id=binding.workspace_id,
        temporal_schedule_id=binding.temporal_schedule_id,
        create_payload_hash=create.payload_hash,
        employee_release_id=binding.employee_release_id,
        service_principal_id=binding.service_principal_id,
        status=binding.status,
        current_revision=binding.current_revision,
        version=binding.version,
        spec=ScheduleSpecInput.model_validate(revision.spec),
        task_template=template,
        input_digest=revision.input_digest,
        revision_created_by=revision.created_by,
        revision_created_at=revision.created_at,
        created_at=binding.created_at,
        temporal_sync_status=sync_status,
        owner_principal_id=owner,
    )


def _is_automatic_slot(spec: ScheduleSpecInput, nominal_at: datetime) -> bool:
    """Reserve no periodic second for an independently identified manual action."""
    if isinstance(spec.timing, IntervalScheduleTiming):
        return int(nominal_at.timestamp()) % spec.timing.every_seconds == 0
    return nominal_at.second == 0


def _digest(value: dict[str, object]) -> str:
    encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _control_receipt(dispatch: TemporalDispatchRecord) -> ScheduleControlReceiptRecord:
    payload = dispatch.payload
    return ScheduleControlReceiptRecord(
        schedule_id=dispatch.target_id,
        command_id=dispatch.command_id,
        operation=str(payload["operation"]),
        status=dispatch.status,
        requested_version=int(str(payload.get("expected_version", payload.get("version", 1)))),
        temporal_request_id=str(dispatch.temporal_request_id),
        error_code=dispatch.last_error_code,
    )


def _occurrence_record(occurrence: ScheduleOccurrence) -> ScheduleOccurrenceRecord:
    return ScheduleOccurrenceRecord(
        id=occurrence.id,
        schedule_id=occurrence.schedule_id,
        occurrence_key=occurrence.occurrence_key,
        scheduled_at=occurrence.scheduled_at,
        trigger_kind=occurrence.trigger_kind,
        task_id=occurrence.task_id,
        workflow_id=occurrence.workflow_id,
        run_id=occurrence.run_id,
        result=occurrence.result,
        created_at=occurrence.created_at,
    )


@dataclass(frozen=True, slots=True)
class ScheduleCreateCommand:
    dispatch_id: UUID
    tenant_id: UUID
    schedule_id: UUID
    temporal_schedule_id: str
    organization_id: UUID
    workspace_id: UUID
    employee_release_id: UUID
    service_principal_id: UUID
    revision: int
    spec: ScheduleSpecInput
    payload_hash: str
    correlation_id: str
    trace_id: str
    workflow_input_version: Literal[1, 2] = 1
    actor_id: UUID | None = None
    actor_type: str | None = None
    authentication_method: str | None = None
    may_send: bool = True
    was_uncertain: bool = False


@dataclass(frozen=True, slots=True)
class ScheduleStateCommand:
    dispatch_id: UUID
    tenant_id: UUID
    schedule_id: UUID
    temporal_schedule_id: str
    organization_id: UUID
    workspace_id: UUID
    employee_release_id: UUID
    service_principal_id: UUID
    actor_id: UUID
    actor_type: str
    authentication_method: str
    operation: str
    expected_version: int
    revision: int
    next_revision: int | None
    spec: ScheduleSpecInput | None
    task_template: ScheduleInputTemplate | None
    nominal_at: datetime | None
    backfill_start_at: datetime | None
    backfill_end_at: datetime | None
    max_backfill_occurrences: int | None
    source_status: str
    target_status: str
    create_payload_hash: str
    temporal_request_id: str
    correlation_id: str
    trace_id: str
    workflow_input_version: Literal[1, 2] = 1
    may_send: bool = True
    was_uncertain: bool = False
    native_receipt_version: Literal[1] | None = None
    superseded: bool = False
    stop_fence: bool = False


class SqlScheduleControlStore:
    """Leased transport for Schedule control commands, never a timer source."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlScheduleControlStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def claim_creates(
        self,
        *,
        worker_id: str,
        now: datetime,
        lease_duration: timedelta,
        batch_size: int,
    ) -> tuple[ScheduleCreateCommand, ...]:
        async with self._session_factory() as session, session.begin():
            records = (
                await session.scalars(
                    select(TemporalDispatchRecord)
                    .where(
                        TemporalDispatchRecord.kind == "schedule_control",
                        TemporalDispatchRecord.payload["operation"].astext == "create",
                        or_(
                            and_(
                                TemporalDispatchRecord.status.in_(("pending", "outcome_unknown")),
                                TemporalDispatchRecord.available_at <= now,
                            ),
                            and_(
                                TemporalDispatchRecord.status == "leased",
                                TemporalDispatchRecord.lease_expires_at <= now,
                            ),
                        ),
                    )
                    .order_by(
                        TemporalDispatchRecord.available_at,
                        TemporalDispatchRecord.created_at,
                        TemporalDispatchRecord.id,
                    )
                    .limit(batch_size)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            claimed: list[ScheduleCreateCommand] = []
            for record in records:
                uncertain = record.status in {"leased", "outcome_unknown"}
                binding = await session.scalar(
                    select(ScheduleBinding).where(
                        ScheduleBinding.tenant_id == record.tenant_id,
                        ScheduleBinding.id == record.target_id,
                    )
                )
                revision = await session.scalar(
                    select(ScheduleRevision).where(
                        ScheduleRevision.tenant_id == record.tenant_id,
                        ScheduleRevision.schedule_id == record.target_id,
                        ScheduleRevision.revision == 1,
                    )
                )
                payload = record.payload
                if (
                    binding is None
                    or revision is None
                    or binding.status != "paused"
                    or binding.version != 1
                    or binding.current_revision != 1
                    or (record.expires_at <= now and payload.get("workflow_input_version") != 2)
                    or record.payload_hash != _digest(payload)
                    or payload.get("schedule_id") != str(record.target_id)
                    or payload.get("tenant_id") != str(record.tenant_id)
                    or payload.get("temporal_schedule_id") != binding.temporal_schedule_id
                    or payload.get("organization_id") != str(binding.organization_id)
                    or payload.get("workspace_id") != str(binding.workspace_id)
                    or payload.get("employee_release_id") != str(binding.employee_release_id)
                    or payload.get("service_principal_id") != str(binding.service_principal_id)
                    or payload.get("revision") != 1
                    or payload.get("version") != 1
                    or payload.get("spec") != revision.spec
                    or payload.get("task_template") != revision.input_manifest
                    or payload.get("input_digest") != revision.input_digest
                ):
                    record.status = "rejected"
                    record.last_error_code = "schedule_create_command_invalid"
                    continue
                try:
                    spec = ScheduleSpecInput.model_validate(payload["spec"])
                    template = parse_schedule_input_template(payload["task_template"])
                except (KeyError, ValueError):
                    record.status = "rejected"
                    record.last_error_code = "schedule_create_payload_invalid"
                    continue
                formal = isinstance(template, FormalScheduleTaskTemplate)
                try:
                    if formal:
                        await read_formal_schedule_revision(
                            session, record.tenant_id, binding.id, 1
                        )
                        source = None
                    else:
                        source = await _resolve_creation_source(
                            session,
                            tenant_id=record.tenant_id,
                            workspace_id=binding.workspace_id,
                            employee_release_id=binding.employee_release_id,
                            artifact_id=template.artifact_id,
                            artifact_version=template.artifact_version,
                        )
                except (InvalidMutation, ResourceNotFound):
                    if formal:
                        record.status = "rejected"
                        record.last_error_code = "schedule_formal_create_reference_invalid"
                        continue
                    source = None
                identity = await session.scalar(
                    select(ServiceIdentity.id).where(
                        ServiceIdentity.tenant_id == record.tenant_id,
                        ServiceIdentity.principal_id == binding.service_principal_id,
                        ServiceIdentity.status == "active",
                    )
                )
                if (
                    not formal
                    and (
                        source is None
                        or source.organization_id != binding.organization_id
                        or source.artifact_checksum != template.expected_checksum
                    )
                ) or (identity is None and not formal):
                    record.status = "rejected"
                    record.last_error_code = "schedule_create_reference_invalid"
                    continue
                record.status = "leased"
                record.attempt_count += 1
                record.lease_owner = worker_id
                record.lease_expires_at = now + lease_duration
                claimed.append(
                    ScheduleCreateCommand(
                        dispatch_id=record.id,
                        tenant_id=record.tenant_id,
                        schedule_id=record.target_id,
                        temporal_schedule_id=binding.temporal_schedule_id,
                        organization_id=binding.organization_id,
                        workspace_id=binding.workspace_id,
                        employee_release_id=binding.employee_release_id,
                        service_principal_id=binding.service_principal_id,
                        revision=1,
                        spec=spec,
                        payload_hash=record.payload_hash,
                        correlation_id=str(payload["correlation_id"]),
                        trace_id=str(payload["trace_id"]),
                        workflow_input_version=2 if formal else 1,
                        actor_id=record.actor_id if formal else None,
                        actor_type=str(payload.get("actor_type")) if formal else None,
                        authentication_method=str(payload.get("authentication_method"))
                        if formal
                        else None,
                        may_send=record.expires_at > now,
                        was_uncertain=uncertain,
                    )
                )
            await session.flush()
            return tuple(claimed)

    async def finish_create(
        self,
        *,
        dispatch_id: UUID,
        worker_id: str,
        now: datetime,
        status: str,
        error_code: str | None = None,
    ) -> None:
        if status not in {"acknowledged", "outcome_unknown", "quarantined", "rejected"}:
            raise ValueError("unsupported Schedule command result")
        async with self._session_factory() as session, session.begin():
            record = await session.scalar(
                select(TemporalDispatchRecord)
                .where(
                    TemporalDispatchRecord.id == dispatch_id,
                    TemporalDispatchRecord.kind == "schedule_control",
                    TemporalDispatchRecord.status == "leased",
                    TemporalDispatchRecord.lease_owner == worker_id,
                )
                .with_for_update()
            )
            if record is None:
                return
            record.status = status
            record.last_error_code = error_code
            record.lease_owner = None
            record.lease_expires_at = None
            if status == "outcome_unknown":
                record.available_at = now + timedelta(seconds=5)

    async def claim_states(
        self,
        *,
        worker_id: str,
        now: datetime,
        lease_duration: timedelta,
        batch_size: int,
    ) -> tuple[ScheduleStateCommand, ...]:
        async with self._session_factory() as session, session.begin():
            records = (
                await session.scalars(
                    select(TemporalDispatchRecord)
                    .where(
                        TemporalDispatchRecord.kind == "schedule_control",
                        TemporalDispatchRecord.payload["operation"].astext.in_(
                            ("enable", "pause", "resume", "delete", "revise", "trigger", "backfill")
                        ),
                        or_(
                            and_(
                                TemporalDispatchRecord.status.in_(("pending", "outcome_unknown")),
                                TemporalDispatchRecord.available_at <= now,
                            ),
                            and_(
                                TemporalDispatchRecord.status == "leased",
                                TemporalDispatchRecord.lease_expires_at <= now,
                            ),
                        ),
                    )
                    .order_by(
                        case(
                            (
                                and_(
                                    cast(
                                        TemporalDispatchRecord.payload["stop_fence_version"].astext,
                                        String,
                                    )
                                    == "1",
                                    TemporalDispatchRecord.payload["operation"].astext == "delete",
                                ),
                                0,
                            ),
                            (
                                and_(
                                    cast(
                                        TemporalDispatchRecord.payload["stop_fence_version"].astext,
                                        String,
                                    )
                                    == "1",
                                    TemporalDispatchRecord.payload["operation"].astext == "pause",
                                ),
                                1,
                            ),
                            else_=2,
                        ),
                        TemporalDispatchRecord.available_at,
                        TemporalDispatchRecord.created_at,
                        TemporalDispatchRecord.id,
                    )
                    .limit(batch_size)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            claimed: list[ScheduleStateCommand] = []
            for record in records:
                uncertain = record.status in {"leased", "outcome_unknown"}
                binding = await session.scalar(
                    select(ScheduleBinding).where(
                        ScheduleBinding.tenant_id == record.tenant_id,
                        ScheduleBinding.id == record.target_id,
                    )
                )
                create = await session.scalar(
                    select(TemporalDispatchRecord).where(
                        TemporalDispatchRecord.tenant_id == record.tenant_id,
                        TemporalDispatchRecord.kind == "schedule_control",
                        TemporalDispatchRecord.target_id == record.target_id,
                        TemporalDispatchRecord.payload["operation"].astext == "create",
                    )
                )
                payload = record.payload
                operation = str(payload.get("operation"))
                receipt_version = payload.get("native_receipt_version")
                stop_fence = payload.get("stop_fence_version") == 1
                try:
                    superseded = (
                        binding is not None
                        and create is not None
                        and create.payload.get("workflow_input_version") == 2
                        and await control_superseded(session, binding, record)
                    )
                    if "stop_fence_version" in payload:
                        if (
                            not stop_fence
                            or type(payload["stop_fence_version"]) is not int
                            or create is None
                            or create.payload.get("workflow_input_version") != 2
                            or operation not in {"pause", "delete"}
                        ):
                            raise InvalidMutation("Formal Schedule stop command is invalid")
                        stop_references(payload)
                except InvalidMutation:
                    record.status = "quarantined"
                    record.last_error_code = "schedule_stop_reference_invalid"
                    continue
                historic = superseded or stop_fence
                next_revision_number = payload.get("next_revision")
                expected_transition = {
                    "enable": ("paused", "enabled"),
                    "pause": (payload.get("source_status") if stop_fence else "enabled", "paused"),
                    "resume": ("paused", "enabled"),
                    "delete": (payload.get("source_status"), "deleted"),
                    "revise": (payload.get("source_status"), payload.get("source_status")),
                    "trigger": (payload.get("source_status"), payload.get("source_status")),
                    "backfill": (payload.get("source_status"), payload.get("source_status")),
                }.get(operation)
                next_revision = (
                    await session.scalar(
                        select(ScheduleRevision).where(
                            ScheduleRevision.tenant_id == record.tenant_id,
                            ScheduleRevision.schedule_id == record.target_id,
                            ScheduleRevision.revision == payload.get("next_revision"),
                        )
                    )
                    if operation == "revise"
                    else None
                )
                current_revision = (
                    await session.scalar(
                        select(ScheduleRevision).where(
                            ScheduleRevision.tenant_id == record.tenant_id,
                            ScheduleRevision.schedule_id == record.target_id,
                            ScheduleRevision.revision == payload.get("revision"),
                        )
                    )
                    if binding is not None and operation in {"trigger", "backfill"}
                    else None
                )
                if (
                    binding is None
                    or create is None
                    or create.status != "acknowledged"
                    or expected_transition is None
                    or (
                        record.expires_at <= now
                        and create.payload.get("workflow_input_version") != 2
                    )
                    or record.payload_hash != _digest(payload)
                    or record.temporal_request_id != str(record.command_id)
                    or (
                        receipt_version is not None
                        and (
                            type(receipt_version) is not int
                            or receipt_version != 1
                            or create.payload.get("workflow_input_version") != 2
                            or operation not in {"trigger", "backfill", "enable", "resume"}
                        )
                    )
                    or payload.get("tenant_id") != str(record.tenant_id)
                    or payload.get("schedule_id") != str(record.target_id)
                    or payload.get("temporal_schedule_id") != binding.temporal_schedule_id
                    or payload.get("organization_id") != str(binding.organization_id)
                    or payload.get("workspace_id") != str(binding.workspace_id)
                    or (
                        not historic
                        and payload.get("employee_release_id") != str(binding.employee_release_id)
                    )
                    or payload.get("service_principal_id") != str(binding.service_principal_id)
                    or (not historic and payload.get("expected_version") != binding.version)
                    or (not historic and payload.get("revision") != binding.current_revision)
                    or (not historic and payload.get("source_status") != binding.status)
                    or payload.get("target_status") != expected_transition[1]
                    or payload.get("source_status") != expected_transition[0]
                    or payload.get("create_payload_hash") != create.payload_hash
                    or (
                        operation in {"trigger", "backfill"}
                        and payload.get("source_status") not in {"paused", "enabled"}
                    )
                    or (operation in {"trigger", "backfill"} and current_revision is None)
                    or (
                        operation == "backfill"
                        and current_revision is not None
                        and payload.get("max_backfill_occurrences")
                        != current_revision.spec.get("max_backfill_occurrences")
                    )
                    or (
                        operation == "revise"
                        and (
                            next_revision is None
                            or not isinstance(next_revision_number, int)
                            or next_revision_number <= int(str(payload["revision"]))
                            or next_revision.spec != payload.get("spec")
                            or next_revision.input_manifest != payload.get("task_template")
                            or next_revision.input_digest != payload.get("input_digest")
                        )
                    )
                ):
                    record.status = "rejected"
                    record.last_error_code = "schedule_state_command_invalid"
                    continue
                try:
                    spec = (
                        ScheduleSpecInput.model_validate(payload["spec"])
                        if operation == "revise"
                        else ScheduleSpecInput.model_validate(current_revision.spec)
                        if current_revision is not None
                        else None
                    )
                    task_template = (
                        parse_schedule_input_template(payload["task_template"])
                        if operation == "revise"
                        else None
                    )
                    if create.payload.get("workflow_input_version") == 2:
                        selected_revision = (
                            int(str(payload["next_revision"]))
                            if operation == "revise"
                            else int(str(payload["revision"]))
                        )
                        if operation in {"enable", "resume", "revise", "trigger", "backfill"}:
                            await read_formal_schedule_revision(
                                session, record.tenant_id, binding.id, selected_revision
                            )
                    nominal_at = (
                        datetime.fromisoformat(str(payload["nominal_at"]))
                        if operation == "trigger"
                        else None
                    )
                    if nominal_at is not None and (
                        nominal_at.tzinfo is None
                        or nominal_at.microsecond != 0
                        or (spec is not None and _is_automatic_slot(spec, nominal_at))
                    ):
                        raise ValueError("manual occurrence time is invalid")
                    backfill_start_at = (
                        datetime.fromisoformat(str(payload["start_at"]))
                        if operation == "backfill"
                        else None
                    )
                    backfill_end_at = (
                        datetime.fromisoformat(str(payload["end_at"]))
                        if operation == "backfill"
                        else None
                    )
                    max_backfill_occurrences = (
                        int(str(payload["max_backfill_occurrences"]))
                        if operation == "backfill"
                        else None
                    )
                    if operation == "backfill" and (
                        backfill_start_at is None
                        or backfill_end_at is None
                        or backfill_start_at.tzinfo is None
                        or backfill_end_at.tzinfo is None
                        or backfill_end_at <= backfill_start_at
                        or backfill_end_at > now
                        or backfill_end_at - backfill_start_at > timedelta(days=31)
                        or max_backfill_occurrences is None
                        or not 1 <= max_backfill_occurrences <= 100
                    ):
                        raise ValueError("backfill window or limit is invalid")
                except (KeyError, ValueError, InvalidMutation, ResourceNotFound):
                    record.status = "rejected"
                    record.last_error_code = "schedule_revision_payload_invalid"
                    continue
                record.status = "leased"
                record.attempt_count += 1
                record.lease_owner = worker_id
                record.lease_expires_at = now + lease_duration
                claimed.append(
                    ScheduleStateCommand(
                        dispatch_id=record.id,
                        tenant_id=record.tenant_id,
                        schedule_id=record.target_id,
                        temporal_schedule_id=binding.temporal_schedule_id,
                        organization_id=binding.organization_id,
                        workspace_id=binding.workspace_id,
                        employee_release_id=UUID(str(payload["employee_release_id"])),
                        service_principal_id=binding.service_principal_id,
                        actor_id=record.actor_id,
                        actor_type=str(payload["actor_type"]),
                        authentication_method=str(payload["authentication_method"]),
                        operation=operation,
                        expected_version=int(str(payload["expected_version"])),
                        revision=int(str(payload["revision"])),
                        next_revision=(
                            int(str(payload["next_revision"])) if operation == "revise" else None
                        ),
                        spec=spec,
                        task_template=task_template,
                        nominal_at=nominal_at,
                        backfill_start_at=backfill_start_at,
                        backfill_end_at=backfill_end_at,
                        max_backfill_occurrences=max_backfill_occurrences,
                        source_status=str(payload["source_status"]),
                        target_status=str(payload["target_status"]),
                        create_payload_hash=create.payload_hash,
                        temporal_request_id=str(record.temporal_request_id),
                        correlation_id=str(payload["correlation_id"]),
                        trace_id=str(payload["trace_id"]),
                        workflow_input_version=2
                        if create.payload.get("workflow_input_version") == 2
                        else 1,
                        may_send=record.expires_at > now,
                        was_uncertain=uncertain,
                        native_receipt_version=1 if receipt_version == 1 else None,
                        superseded=superseded,
                        stop_fence=stop_fence,
                    )
                )
            await session.flush()
            return tuple(claimed)

    async def require_state_send(self, command: ScheduleStateCommand) -> None:
        async with self._session_factory() as session:
            binding = await session.get(ScheduleBinding, command.schedule_id)
            record = await session.get(TemporalDispatchRecord, command.dispatch_id)
            if (
                binding is None
                or record is None
                or binding.tenant_id != command.tenant_id
                or record.tenant_id != command.tenant_id
                or record.target_id != binding.id
            ):
                raise InvalidMutation("Formal Schedule original send scope is unavailable")
            if await control_superseded(session, binding, record):
                raise SupersededScheduleControl("A later authorized stop forbids this send")

    async def finish_state(
        self,
        *,
        dispatch_id: UUID,
        worker_id: str,
        now: datetime,
        status: str,
        error_code: str | None = None,
    ) -> None:
        if status not in {"acknowledged", "outcome_unknown", "quarantined", "rejected"}:
            raise ValueError("unsupported Schedule state result")
        async with self._session_factory() as session, session.begin():
            record = await session.scalar(
                select(TemporalDispatchRecord)
                .where(
                    TemporalDispatchRecord.id == dispatch_id,
                    TemporalDispatchRecord.kind == "schedule_control",
                    TemporalDispatchRecord.status == "leased",
                    TemporalDispatchRecord.lease_owner == worker_id,
                )
                .with_for_update()
            )
            if record is None:
                return
            if status == "acknowledged":
                binding = await session.scalar(
                    select(ScheduleBinding)
                    .where(
                        ScheduleBinding.tenant_id == record.tenant_id,
                        ScheduleBinding.id == record.target_id,
                    )
                    .with_for_update()
                )
                payload = record.payload
                superseded = binding is not None and await control_superseded(
                    session, binding, record
                )
                if superseded:
                    if payload.get("operation") == "revise" and binding is not None:
                        next_revision = int(str(payload["next_revision"]))
                        original = await read_formal_schedule_revision(
                            session, record.tenant_id, record.target_id, next_revision
                        )
                        if binding.current_revision == payload.get("revision"):
                            binding.current_revision = next_revision
                            binding.employee_release_id = original.request.employee_release_id
                            binding.version += 1
                    # Confirm only the past effect; a newer stop owns current state.
                elif (
                    binding is None
                    or (
                        not payload.get("stop_fence_version")
                        and (
                            binding.version != payload.get("expected_version")
                            or binding.status != payload.get("source_status")
                        )
                    )
                    or (payload.get("stop_fence_version") and binding.status == "deleted")
                ):
                    status = "quarantined"
                    error_code = "schedule_state_acknowledgement_conflict"
                else:
                    if payload.get("operation") == "revise":
                        if payload.get("workflow_input_version") == 2:
                            original = await read_formal_schedule_revision(
                                session,
                                record.tenant_id,
                                record.target_id,
                                int(str(payload["next_revision"])),
                            )
                            if payload.get("next_employee_release_id") != str(
                                original.request.employee_release_id
                            ):
                                raise InvalidMutation(
                                    "Formal Schedule acknowledgement has another selected release"
                                )
                            binding.employee_release_id = original.request.employee_release_id
                        binding.current_revision = int(str(payload["next_revision"]))
                    if payload.get("operation") not in {"trigger", "backfill"}:
                        binding.status = str(payload["target_status"])
                        binding.version += 1
            record.status = status
            record.last_error_code = error_code
            record.lease_owner = None
            record.lease_expires_at = None
            if status == "outcome_unknown":
                record.available_at = now + timedelta(seconds=5)
