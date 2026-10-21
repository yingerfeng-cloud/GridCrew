"""Authorized M2 Schedule creation and scoped query use cases."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from gridcrew_contracts import ScheduleSpecInput, ScheduleTaskTemplate
from gridcrew_contracts.schedules import ScheduleInputTemplate
from gridcrew_domain import ActorType

from gridcrew_application.authorization import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationRequest,
    ResourceScope,
)
from gridcrew_application.platform import (
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidCursor,
    InvalidMutation,
    MutationMetadata,
    Page,
    ResourceNotFound,
    mutation_metadata,
)
from gridcrew_application.policy import (
    Action,
    AuthorizationService,
    ResourceAttributes,
    evaluate,
)
from gridcrew_application.tasks import TaskStore, _validate_source


@dataclass(frozen=True, slots=True)
class ScheduleRecord:
    id: UUID
    tenant_id: UUID
    business_key: str
    organization_id: UUID
    workspace_id: UUID
    temporal_schedule_id: str
    create_payload_hash: str
    employee_release_id: UUID
    service_principal_id: UUID
    status: str
    current_revision: int
    version: int
    spec: ScheduleSpecInput
    task_template: ScheduleInputTemplate
    input_digest: str
    revision_created_by: UUID
    revision_created_at: datetime
    created_at: datetime
    temporal_sync_status: str


@dataclass(frozen=True, slots=True)
class ScheduleControlReceiptRecord:
    schedule_id: UUID
    command_id: UUID
    operation: str
    status: str
    requested_version: int
    temporal_request_id: str
    error_code: str | None


@dataclass(frozen=True, slots=True)
class ScheduleOccurrenceRecord:
    id: UUID
    schedule_id: UUID
    occurrence_key: str
    scheduled_at: datetime
    trigger_kind: str
    task_id: UUID
    workflow_id: str | None
    run_id: str | None
    result: str
    created_at: datetime


class ScheduleStore(Protocol):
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
    ) -> ScheduleRecord: ...

    async def get_schedule(self, tenant_id: UUID, schedule_id: UUID) -> ScheduleRecord | None: ...

    async def list_schedules(self, tenant_id: UUID) -> tuple[ScheduleRecord, ...]: ...

    async def enqueue_state_control(
        self,
        *,
        context: ActorContext,
        schedule_id: UUID,
        operation: str,
        expected_version: int,
        metadata: MutationMetadata,
    ) -> ScheduleControlReceiptRecord: ...

    async def enqueue_revision(
        self,
        *,
        context: ActorContext,
        schedule_id: UUID,
        expected_version: int,
        spec: ScheduleSpecInput,
        task_template: ScheduleTaskTemplate,
        metadata: MutationMetadata,
    ) -> ScheduleControlReceiptRecord: ...

    async def enqueue_trigger(
        self,
        *,
        context: ActorContext,
        schedule_id: UUID,
        expected_version: int,
        metadata: MutationMetadata,
    ) -> ScheduleControlReceiptRecord: ...

    async def enqueue_backfill(
        self,
        *,
        context: ActorContext,
        schedule_id: UUID,
        expected_version: int,
        start_at: datetime,
        end_at: datetime,
        metadata: MutationMetadata,
    ) -> ScheduleControlReceiptRecord: ...

    async def get_control_receipt(
        self, tenant_id: UUID, schedule_id: UUID, command_id: UUID
    ) -> ScheduleControlReceiptRecord | None: ...

    async def list_occurrences(
        self,
        tenant_id: UUID,
        schedule_id: UUID,
        *,
        limit: int,
        cursor: str | None,
    ) -> Page[ScheduleOccurrenceRecord]: ...


class ScheduleService:
    def __init__(
        self,
        authorization: AuthorizationService,
        store: ScheduleStore,
        task_store: TaskStore,
        *,
        environment: str,
    ) -> None:
        self._authorization = authorization
        self._store = store
        self._task_store = task_store
        self._environment = environment

    async def create_schedule(
        self,
        subject: AuthorizationSubject,
        *,
        business_key: str,
        workspace_id: UUID,
        employee_release_id: UUID,
        service_principal_id: UUID,
        spec: ScheduleSpecInput,
        task_template: ScheduleTaskTemplate,
        reason: str,
        idempotency_key: str,
    ) -> ScheduleRecord:
        if (
            not business_key
            or len(business_key) > 128
            or any(
                character not in "abcdefghijklmnopqrstuvwxyz0123456789-"
                for character in business_key
            )
            or business_key[0] not in "abcdefghijklmnopqrstuvwxyz0123456789"
        ):
            raise InvalidMutation("business_key must use lowercase letters, digits, and hyphens")
        normalized_reason = reason.strip()
        if not normalized_reason or len(normalized_reason) > 512:
            raise InvalidMutation("reason must be non-blank and at most 512 characters")
        if not task_template.goal.strip():
            raise InvalidMutation("scheduled task goal must be non-blank")
        if task_template.approver_principal_id == service_principal_id:
            raise AuthorizationDenied("the scheduled requester cannot approve its own task")
        if task_template.escalation_principal_id == service_principal_id:
            raise AuthorizationDenied("the escalation principal must be independent")
        source = await self._task_store.resolve_creation_source(
            tenant_id=subject.tenant_id,
            workspace_id=workspace_id,
            employee_release_id=employee_release_id,
            artifact_id=task_template.artifact_id,
            artifact_version=task_template.artifact_version,
        )
        if source is None:
            raise ResourceNotFound("schedule input or employee release not found")
        _validate_source(
            source,
            environment=self._environment,
            expected_checksum=task_template.expected_checksum,
        )
        scope = ResourceScope(
            subject.tenant_id,
            organization_id=source.organization_id,
            workspace_id=workspace_id,
        )
        context, decision = await self._require(
            subject,
            Action.SCHEDULE_MANAGE,
            None,
            scope,
            ResourceAttributes(owner_principal_id=source.owner_principal_id),
        )
        service_context, service_decision = await self._authorization.authorize(
            principal_id=service_principal_id,
            actor_type=ActorType.SERVICE,
            authentication_method=AuthenticationMethod.SERVICE_BEARER,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action=Action.TASK_CREATE.value,
                resource_type="task",
                resource_id=employee_release_id,
                scope=scope,
            ),
            resource=ResourceAttributes(
                owner_principal_id=source.owner_principal_id,
                status=source.release_status,
            ),
            source_fingerprint=f"schedule-create:{subject.source_fingerprint}"[:128],
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if service_context is None or not service_decision.allowed:
            raise AuthorizationDenied("the schedule service identity cannot create this task")
        spec_payload = spec.model_dump(mode="json")
        task_payload = task_template.model_dump(mode="json")
        return await self._store.create_schedule(
            context=context,
            business_key=business_key,
            organization_id=source.organization_id,
            workspace_id=workspace_id,
            employee_release_id=employee_release_id,
            service_principal_id=service_principal_id,
            spec=spec,
            task_template=task_template,
            metadata=mutation_metadata(
                context,
                decision,
                Action.SCHEDULE_MANAGE,
                idempotency_key,
                {
                    "operation": "create",
                    "business_key": business_key,
                    "workspace_id": workspace_id,
                    "employee_release_id": employee_release_id,
                    "service_principal_id": service_principal_id,
                    "spec": spec_payload,
                    "task_template": task_payload,
                    "service_policy_versions": service_decision.policy_versions,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def get_schedule(
        self, subject: AuthorizationSubject, schedule_id: UUID
    ) -> ScheduleRecord:
        record = await self._store.get_schedule(subject.tenant_id, schedule_id)
        if record is None:
            raise ResourceNotFound("schedule not found")
        await self._require(
            subject,
            Action.SCHEDULE_READ,
            schedule_id,
            _scope(record),
            ResourceAttributes(status=record.status),
        )
        return record

    async def request_state_control(
        self,
        subject: AuthorizationSubject,
        schedule_id: UUID,
        *,
        operation: str,
        expected_version: int,
        reason: str,
        idempotency_key: str,
    ) -> ScheduleControlReceiptRecord:
        action = {
            "enable": Action.SCHEDULE_ENABLE,
            "pause": Action.SCHEDULE_MANAGE,
            "resume": Action.SCHEDULE_ENABLE,
            "delete": Action.SCHEDULE_MANAGE,
        }.get(operation)
        if action is None:
            raise InvalidMutation("unsupported Schedule control operation")
        if expected_version < 1:
            raise InvalidMutation("expected_version must be positive")
        normalized_reason = reason.strip()
        if not normalized_reason or len(normalized_reason) > 512:
            raise InvalidMutation("reason must be non-blank and at most 512 characters")
        record = await self._store.get_schedule(subject.tenant_id, schedule_id)
        if record is None:
            raise ResourceNotFound("schedule not found")
        context, decision = await self._require(
            subject,
            action,
            schedule_id,
            _scope(record),
            ResourceAttributes(status=record.status),
        )
        if operation in {"enable", "resume"}:
            source = await self._task_store.resolve_creation_source(
                tenant_id=subject.tenant_id,
                workspace_id=record.workspace_id,
                employee_release_id=record.employee_release_id,
                artifact_id=record.task_template.artifact_id,
                artifact_version=record.task_template.artifact_version,
            )
            if source is None:
                raise ResourceNotFound("schedule input or employee release not found")
            _validate_source(
                source,
                environment=self._environment,
                expected_checksum=record.task_template.expected_checksum,
            )
            service_context, service_decision = await self._authorization.authorize(
                principal_id=record.service_principal_id,
                actor_type=ActorType.SERVICE,
                authentication_method=AuthenticationMethod.SERVICE_BEARER,
                tenant_id=subject.tenant_id,
                request=AuthorizationRequest(
                    action=Action.TASK_CREATE.value,
                    resource_type="task",
                    resource_id=record.employee_release_id,
                    scope=_scope(record),
                ),
                resource=ResourceAttributes(
                    owner_principal_id=source.owner_principal_id,
                    status=source.release_status,
                ),
                source_fingerprint=f"schedule-control:{subject.source_fingerprint}"[:128],
                correlation_id=subject.correlation_id,
                trace_id=subject.trace_id,
            )
            if service_context is None or not service_decision.allowed:
                raise AuthorizationDenied("the schedule service identity cannot create this task")
        return await self._store.enqueue_state_control(
            context=context,
            schedule_id=schedule_id,
            operation=operation,
            expected_version=expected_version,
            metadata=mutation_metadata(
                context,
                decision,
                action,
                idempotency_key,
                {
                    "operation": operation,
                    "schedule_id": schedule_id,
                    "expected_version": expected_version,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def request_revision(
        self,
        subject: AuthorizationSubject,
        schedule_id: UUID,
        *,
        expected_version: int,
        spec: ScheduleSpecInput,
        task_template: ScheduleTaskTemplate,
        reason: str,
        idempotency_key: str,
    ) -> ScheduleControlReceiptRecord:
        if expected_version < 1:
            raise InvalidMutation("expected_version must be positive")
        normalized_reason = reason.strip()
        if not normalized_reason or len(normalized_reason) > 512:
            raise InvalidMutation("reason must be non-blank and at most 512 characters")
        if not task_template.goal.strip():
            raise InvalidMutation("scheduled task goal must be non-blank")
        record = await self._store.get_schedule(subject.tenant_id, schedule_id)
        if record is None:
            raise ResourceNotFound("schedule not found")
        if task_template.approver_principal_id == record.service_principal_id:
            raise AuthorizationDenied("the scheduled requester cannot approve its own task")
        if task_template.escalation_principal_id == record.service_principal_id:
            raise AuthorizationDenied("the escalation principal must be independent")
        source = await self._task_store.resolve_creation_source(
            tenant_id=subject.tenant_id,
            workspace_id=record.workspace_id,
            employee_release_id=record.employee_release_id,
            artifact_id=task_template.artifact_id,
            artifact_version=task_template.artifact_version,
        )
        if source is None:
            raise ResourceNotFound("schedule input or employee release not found")
        _validate_source(
            source,
            environment=self._environment,
            expected_checksum=task_template.expected_checksum,
        )
        if source.organization_id != record.organization_id:
            raise AuthorizationDenied("schedule source is outside its original organization")
        context, decision = await self._require(
            subject,
            Action.SCHEDULE_MANAGE,
            schedule_id,
            _scope(record),
            ResourceAttributes(status=record.status),
        )
        service_context, service_decision = await self._authorization.authorize(
            principal_id=record.service_principal_id,
            actor_type=ActorType.SERVICE,
            authentication_method=AuthenticationMethod.SERVICE_BEARER,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action=Action.TASK_CREATE.value,
                resource_type="task",
                resource_id=record.employee_release_id,
                scope=_scope(record),
            ),
            resource=ResourceAttributes(
                owner_principal_id=source.owner_principal_id,
                status=source.release_status,
            ),
            source_fingerprint=f"schedule-revision:{subject.source_fingerprint}"[:128],
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if service_context is None or not service_decision.allowed:
            raise AuthorizationDenied("the schedule service identity cannot create this task")
        return await self._store.enqueue_revision(
            context=context,
            schedule_id=schedule_id,
            expected_version=expected_version,
            spec=spec,
            task_template=task_template,
            metadata=mutation_metadata(
                context,
                decision,
                Action.SCHEDULE_MANAGE,
                idempotency_key,
                {
                    "operation": "revise",
                    "schedule_id": schedule_id,
                    "expected_version": expected_version,
                    "spec": spec.model_dump(mode="json"),
                    "task_template": task_template.model_dump(mode="json"),
                    "service_policy_versions": service_decision.policy_versions,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def request_trigger(
        self,
        subject: AuthorizationSubject,
        schedule_id: UUID,
        *,
        expected_version: int,
        reason: str,
        idempotency_key: str,
    ) -> ScheduleControlReceiptRecord:
        return await self._request_occurrence_control(
            subject,
            schedule_id,
            expected_version=expected_version,
            reason=reason,
            idempotency_key=idempotency_key,
            operation="trigger",
        )

    async def request_backfill(
        self,
        subject: AuthorizationSubject,
        schedule_id: UUID,
        *,
        expected_version: int,
        start_at: datetime,
        end_at: datetime,
        reason: str,
        idempotency_key: str,
    ) -> ScheduleControlReceiptRecord:
        if start_at.tzinfo is None or end_at.tzinfo is None or end_at <= start_at:
            raise InvalidMutation("backfill requires a bounded timezone-aware window")
        return await self._request_occurrence_control(
            subject,
            schedule_id,
            expected_version=expected_version,
            reason=reason,
            idempotency_key=idempotency_key,
            operation="backfill",
            start_at=start_at,
            end_at=end_at,
        )

    async def _request_occurrence_control(
        self,
        subject: AuthorizationSubject,
        schedule_id: UUID,
        *,
        expected_version: int,
        reason: str,
        idempotency_key: str,
        operation: str,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> ScheduleControlReceiptRecord:
        if expected_version < 1:
            raise InvalidMutation("expected_version must be positive")
        normalized_reason = reason.strip()
        if not normalized_reason or len(normalized_reason) > 512:
            raise InvalidMutation("reason must be non-blank and at most 512 characters")
        record = await self._store.get_schedule(subject.tenant_id, schedule_id)
        if record is None:
            raise ResourceNotFound("schedule not found")
        context, decision = await self._require(
            subject,
            Action.SCHEDULE_BACKFILL if operation == "backfill" else Action.SCHEDULE_TRIGGER,
            schedule_id,
            _scope(record),
            ResourceAttributes(status=record.status),
        )
        source = await self._task_store.resolve_creation_source(
            tenant_id=subject.tenant_id,
            workspace_id=record.workspace_id,
            employee_release_id=record.employee_release_id,
            artifact_id=record.task_template.artifact_id,
            artifact_version=record.task_template.artifact_version,
        )
        if source is None:
            raise ResourceNotFound("schedule input or employee release not found")
        _validate_source(
            source,
            environment=self._environment,
            expected_checksum=record.task_template.expected_checksum,
        )
        service_context, service_decision = await self._authorization.authorize(
            principal_id=record.service_principal_id,
            actor_type=ActorType.SERVICE,
            authentication_method=AuthenticationMethod.SERVICE_BEARER,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action=Action.TASK_CREATE.value,
                resource_type="task",
                resource_id=record.employee_release_id,
                scope=_scope(record),
            ),
            resource=ResourceAttributes(
                owner_principal_id=source.owner_principal_id,
                status=source.release_status,
            ),
            source_fingerprint=f"schedule-{operation}:{subject.source_fingerprint}"[:128],
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if service_context is None or not service_decision.allowed:
            raise AuthorizationDenied("the schedule service identity cannot create this task")
        metadata = mutation_metadata(
            context,
            decision,
            Action.SCHEDULE_BACKFILL if operation == "backfill" else Action.SCHEDULE_TRIGGER,
            idempotency_key,
            {
                "operation": operation,
                "schedule_id": schedule_id,
                "expected_version": expected_version,
                "start_at": start_at,
                "end_at": end_at,
                "reason": normalized_reason,
            },
            reason=normalized_reason,
        )
        if operation == "backfill":
            assert start_at is not None and end_at is not None
            return await self._store.enqueue_backfill(
                context=context,
                schedule_id=schedule_id,
                expected_version=expected_version,
                start_at=start_at,
                end_at=end_at,
                metadata=metadata,
            )
        return await self._store.enqueue_trigger(
            context=context,
            schedule_id=schedule_id,
            expected_version=expected_version,
            metadata=metadata,
        )

    async def get_control_receipt(
        self, subject: AuthorizationSubject, schedule_id: UUID, command_id: UUID
    ) -> ScheduleControlReceiptRecord:
        record = await self.get_schedule(subject, schedule_id)
        receipt = await self._store.get_control_receipt(record.tenant_id, record.id, command_id)
        if receipt is None:
            raise ResourceNotFound("schedule control receipt not found")
        return receipt

    async def list_runs(
        self,
        subject: AuthorizationSubject,
        schedule_id: UUID,
        *,
        limit: int,
        cursor: str | None,
    ) -> Page[ScheduleOccurrenceRecord]:
        record = await self.get_schedule(subject, schedule_id)
        if not 1 <= limit <= 100:
            raise InvalidCursor("limit must be between 1 and 100")
        return await self._store.list_occurrences(
            record.tenant_id, record.id, limit=limit, cursor=cursor
        )

    async def list_schedules(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[ScheduleRecord]:
        snapshot = await self._authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if snapshot is None:
            raise AuthorizationDenied("the requested action is not allowed")
        records = await self._store.list_schedules(subject.tenant_id)
        visible = tuple(
            record
            for record in records
            if evaluate(
                snapshot,
                AuthorizationRequest(
                    action=Action.SCHEDULE_READ.value,
                    resource_type="schedule",
                    resource_id=record.id,
                    scope=_scope(record),
                ),
                ResourceAttributes(status=record.status),
            ).allowed
        )
        return _page(visible, limit=limit, cursor=cursor)

    async def _require(
        self,
        subject: AuthorizationSubject,
        action: Action,
        resource_id: UUID | None,
        scope: ResourceScope,
        resource: ResourceAttributes,
    ) -> tuple[ActorContext, AuthorizationDecision]:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action=action.value,
                resource_type="schedule",
                resource_id=resource_id,
                scope=scope,
            ),
            resource=resource,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("the requested action is not allowed")
        return context, decision


def _scope(record: ScheduleRecord) -> ResourceScope:
    return ResourceScope(
        record.tenant_id,
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
    )


def _page(
    records: tuple[ScheduleRecord, ...], *, limit: int, cursor: str | None
) -> Page[ScheduleRecord]:
    if not 1 <= limit <= 100:
        raise InvalidCursor("limit must be between 1 and 100")
    ordered = tuple(sorted(records, key=lambda item: (item.business_key, item.id)))
    start = 0
    if cursor is not None:
        try:
            padding = "=" * (-len(cursor) % 4)
            raw = base64.b64decode(cursor + padding, altchars=b"-_", validate=True)
            if len(raw) != 16:
                raise ValueError("wrong cursor length")
            cursor_id = UUID(bytes=raw)
        except (ValueError, TypeError) as error:
            raise InvalidCursor("cursor is invalid") from error
        for index, record in enumerate(ordered):
            if record.id == cursor_id:
                start = index + 1
                break
        else:
            raise InvalidCursor("cursor is invalid for the authorized result set")
    items = ordered[start : start + limit]
    next_cursor = None
    if start + limit < len(ordered) and items:
        next_cursor = base64.urlsafe_b64encode(items[-1].id.bytes).rstrip(b"=").decode()
    return Page(items=items, total=len(ordered), next_cursor=next_cursor)
