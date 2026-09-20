"""Authorized, read-only access to append-only M1 audit facts."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from gridcrew_application.authorization import AuthorizationRequest, ResourceScope
from gridcrew_application.platform import (
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidCursor,
    InvalidMutation,
    Page,
    ResourceNotFound,
)
from gridcrew_application.policy import Action, AuthorizationService, evaluate


@dataclass(frozen=True, slots=True)
class AuditEventRecord:
    id: UUID
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    actor_id: UUID
    actor_type: str
    action: str
    object_type: str
    object_id: UUID
    before_summary: dict[str, object] | None
    after_summary: dict[str, object] | None
    reason: str | None
    result: str
    policy_versions: tuple[str, ...]
    schema_version: int
    correlation_id: str
    trace_id: str
    occurred_at: datetime


class AuditStore(Protocol):
    async def list_events(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None,
        action: str | None,
        object_type: str | None,
        organization_id: UUID | None,
        workspace_id: UUID | None,
        occurred_from: datetime | None,
        occurred_to: datetime | None,
    ) -> tuple[AuditEventRecord, ...]: ...

    async def get_event(self, tenant_id: UUID, event_id: UUID) -> AuditEventRecord | None: ...


class AuditService:
    def __init__(self, authorization: AuthorizationService, store: AuditStore) -> None:
        self._authorization = authorization
        self._store = store

    async def list_events(
        self,
        subject: AuthorizationSubject,
        *,
        actor_id: UUID | None,
        action: str | None,
        object_type: str | None,
        organization_id: UUID | None,
        workspace_id: UUID | None,
        occurred_from: datetime | None,
        occurred_to: datetime | None,
        limit: int,
        cursor: str | None,
    ) -> Page[AuditEventRecord]:
        _validate_filters(action, object_type, occurred_from, occurred_to)
        snapshot, decision = await self._authorization.authorize_with_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action=Action.AUDIT_READ.value,
                resource_type="audit_event",
                resource_id=None,
                scope=ResourceScope(subject.tenant_id),
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if snapshot is None or not decision.allowed:
            raise AuthorizationDenied("the requested action is not allowed")
        records = await self._store.list_events(
            subject.tenant_id,
            actor_id=actor_id,
            action=action,
            object_type=object_type,
            organization_id=organization_id,
            workspace_id=workspace_id,
            occurred_from=occurred_from,
            occurred_to=occurred_to,
        )
        visible = tuple(
            record
            for record in records
            if evaluate(
                snapshot,
                AuthorizationRequest(
                    action=Action.AUDIT_READ.value,
                    resource_type="audit_event",
                    resource_id=record.id,
                    scope=_event_scope(record),
                ),
            ).allowed
        )
        return _page(visible, limit=limit, cursor=cursor)

    async def get_event(self, subject: AuthorizationSubject, event_id: UUID) -> AuditEventRecord:
        record = await self._store.get_event(subject.tenant_id, event_id)
        if record is None:
            raise ResourceNotFound("audit event not found")
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action=Action.AUDIT_READ.value,
                resource_type="audit_event",
                resource_id=record.id,
                scope=_event_scope(record),
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("the requested action is not allowed")
        return record


def _event_scope(record: AuditEventRecord) -> ResourceScope:
    return ResourceScope(
        record.tenant_id,
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
    )


def _validate_filters(
    action: str | None,
    object_type: str | None,
    occurred_from: datetime | None,
    occurred_to: datetime | None,
) -> None:
    if action is not None and (not action.strip() or len(action) > 256):
        raise InvalidMutation("action filter is invalid")
    if object_type is not None and (not object_type.strip() or len(object_type) > 128):
        raise InvalidMutation("object_type filter is invalid")
    for value in (occurred_from, occurred_to):
        if value is not None and value.utcoffset() is None:
            raise InvalidMutation("audit time filters must include a timezone")
    if occurred_from is not None and occurred_to is not None and occurred_from > occurred_to:
        raise InvalidMutation("occurred_from must not be after occurred_to")


def _page(
    records: tuple[AuditEventRecord, ...], *, limit: int, cursor: str | None
) -> Page[AuditEventRecord]:
    if limit < 1 or limit > 100:
        raise InvalidCursor("limit must be between 1 and 100")
    ordered = tuple(sorted(records, key=lambda item: (item.occurred_at, item.id), reverse=True))
    start = 0
    if cursor is not None:
        cursor_id = _decode_cursor(cursor)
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


def _decode_cursor(value: str) -> UUID:
    try:
        padding = "=" * (-len(value) % 4)
        raw = base64.b64decode(value + padding, altchars=b"-_", validate=True)
        if len(raw) != 16:
            raise ValueError("wrong cursor length")
        return UUID(bytes=raw)
    except (TypeError, ValueError) as error:
        raise InvalidCursor("cursor is invalid") from error
