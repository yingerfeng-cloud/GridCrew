"""Authorized M1 position-template, position, and digital-employee use cases."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.position_blueprints import PositionBlueprint

from gridcrew_application.authorization import (
    ActorContext,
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
    AuthorizationSnapshot,
    ResourceAttributes,
    evaluate,
)


@dataclass(frozen=True, slots=True)
class PositionTemplateVersionRecord:
    template_id: UUID
    version: int
    name: str
    responsibilities: tuple[str, ...]
    schema_version: int
    checksum: str
    blueprint: PositionBlueprint | None = None


@dataclass(frozen=True, slots=True)
class PositionTemplateRecord:
    id: UUID
    tenant_id: UUID
    business_key: str
    current_version: int
    status: str


@dataclass(frozen=True, slots=True)
class PositionRecord:
    id: UUID
    tenant_id: UUID
    organization_id: UUID
    template_id: UUID
    template_version: int
    business_key: str
    status: str
    version: int


@dataclass(frozen=True, slots=True)
class DigitalEmployeeRecord:
    id: UUID
    tenant_id: UUID
    principal_id: UUID
    display_name: str
    owner_principal_id: UUID
    position_id: UUID
    organization_id: UUID
    active_release_id: UUID | None
    business_key: str
    status: str
    version: int


class WorkforceStore(Protocol):
    async def list_templates(self, tenant_id: UUID) -> tuple[PositionTemplateRecord, ...]: ...

    async def get_template(
        self, tenant_id: UUID, template_id: UUID
    ) -> PositionTemplateRecord | None: ...

    async def list_template_versions(
        self, tenant_id: UUID, template_id: UUID
    ) -> tuple[PositionTemplateVersionRecord, ...]: ...

    async def get_template_version(
        self, tenant_id: UUID, template_id: UUID, version: int
    ) -> PositionTemplateVersionRecord | None: ...

    async def create_template(
        self,
        *,
        context: ActorContext,
        business_key: str,
        name: str,
        responsibilities: tuple[str, ...],
        schema_version: int,
        checksum: str,
        metadata: MutationMetadata,
    ) -> tuple[PositionTemplateRecord, PositionTemplateVersionRecord]: ...

    async def create_template_version(
        self,
        *,
        context: ActorContext,
        template_id: UUID,
        expected_current_version: int,
        name: str,
        responsibilities: tuple[str, ...],
        schema_version: int,
        checksum: str,
        metadata: MutationMetadata,
    ) -> PositionTemplateVersionRecord: ...

    async def list_positions(self, tenant_id: UUID) -> tuple[PositionRecord, ...]: ...

    async def get_position(self, tenant_id: UUID, position_id: UUID) -> PositionRecord | None: ...

    async def organization_exists(self, tenant_id: UUID, organization_id: UUID) -> bool: ...

    async def create_position(
        self,
        *,
        context: ActorContext,
        organization_id: UUID,
        template_id: UUID,
        template_version: int,
        business_key: str,
        metadata: MutationMetadata,
    ) -> PositionRecord: ...

    async def update_position(
        self,
        *,
        context: ActorContext,
        position_id: UUID,
        expected_version: int,
        status: str,
        metadata: MutationMetadata,
    ) -> PositionRecord: ...

    async def list_digital_employees(
        self, tenant_id: UUID
    ) -> tuple[DigitalEmployeeRecord, ...]: ...

    async def get_digital_employee(
        self, tenant_id: UUID, employee_id: UUID
    ) -> DigitalEmployeeRecord | None: ...

    async def owner_is_active_human(self, tenant_id: UUID, principal_id: UUID) -> bool: ...

    async def create_digital_employee(
        self,
        *,
        context: ActorContext,
        business_key: str,
        display_name: str,
        owner_principal_id: UUID,
        position_id: UUID,
        metadata: MutationMetadata,
    ) -> DigitalEmployeeRecord: ...

    async def update_digital_employee(
        self,
        *,
        context: ActorContext,
        employee_id: UUID,
        expected_version: int,
        owner_principal_id: UUID | None,
        position_id: UUID | None,
        status: str | None,
        metadata: MutationMetadata,
    ) -> DigitalEmployeeRecord: ...


class WorkforceService:
    def __init__(self, authorization: AuthorizationService, store: WorkforceStore) -> None:
        self._authorization = authorization
        self._store = store

    async def list_templates(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[PositionTemplateRecord]:
        await self._require(
            subject,
            Action.POSITION_TEMPLATE_READ,
            "position_template",
            subject.tenant_id,
            ResourceScope(subject.tenant_id),
        )
        records = await self._store.list_templates(subject.tenant_id)
        return _page(
            records, limit=limit, cursor=cursor, key=lambda item: (item.business_key, item.id)
        )

    async def get_template(
        self, subject: AuthorizationSubject, template_id: UUID
    ) -> PositionTemplateRecord:
        record = await self._template(subject, template_id)
        await self._require(
            subject,
            Action.POSITION_TEMPLATE_READ,
            "position_template",
            record.id,
            ResourceScope(subject.tenant_id),
        )
        return record

    async def list_template_versions(
        self, subject: AuthorizationSubject, template_id: UUID
    ) -> tuple[PositionTemplateVersionRecord, ...]:
        template = await self._template(subject, template_id)
        await self._require(
            subject,
            Action.POSITION_TEMPLATE_READ,
            "position_template",
            template.id,
            ResourceScope(subject.tenant_id),
        )
        return await self._store.list_template_versions(subject.tenant_id, template.id)

    async def create_template(
        self,
        subject: AuthorizationSubject,
        *,
        business_key: str,
        name: str,
        responsibilities: Sequence[str],
        schema_version: int,
        reason: str,
        idempotency_key: str,
    ) -> tuple[PositionTemplateRecord, PositionTemplateVersionRecord]:
        _business_key(business_key)
        normalized_reason = _reason(reason)
        normalized, checksum = _template_document(name, responsibilities, schema_version)
        context, decision = await self._require(
            subject,
            Action.POSITION_TEMPLATE_MANAGE,
            "position_template",
            subject.tenant_id,
            ResourceScope(subject.tenant_id),
        )
        return await self._store.create_template(
            context=context,
            business_key=business_key,
            name=name,
            responsibilities=normalized,
            schema_version=schema_version,
            checksum=checksum,
            metadata=mutation_metadata(
                context,
                decision,
                Action.POSITION_TEMPLATE_MANAGE,
                idempotency_key,
                {
                    "business_key": business_key,
                    "name": name,
                    "responsibilities": normalized,
                    "schema_version": schema_version,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def create_template_version(
        self,
        subject: AuthorizationSubject,
        template_id: UUID,
        *,
        expected_current_version: int,
        name: str,
        responsibilities: Sequence[str],
        schema_version: int,
        reason: str,
        idempotency_key: str,
    ) -> PositionTemplateVersionRecord:
        if expected_current_version < 1:
            raise InvalidMutation("expected_current_version must be at least 1")
        template = await self._template(subject, template_id)
        normalized_reason = _reason(reason)
        normalized, checksum = _template_document(name, responsibilities, schema_version)
        context, decision = await self._require(
            subject,
            Action.POSITION_TEMPLATE_MANAGE,
            "position_template",
            template.id,
            ResourceScope(subject.tenant_id),
        )
        return await self._store.create_template_version(
            context=context,
            template_id=template.id,
            expected_current_version=expected_current_version,
            name=name,
            responsibilities=normalized,
            schema_version=schema_version,
            checksum=checksum,
            metadata=mutation_metadata(
                context,
                decision,
                Action.POSITION_TEMPLATE_MANAGE,
                idempotency_key,
                {
                    "template_id": template.id,
                    "expected_current_version": expected_current_version,
                    "name": name,
                    "responsibilities": normalized,
                    "schema_version": schema_version,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def list_positions(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[PositionRecord]:
        snapshot = await self._list_snapshot(subject, Action.POSITION_READ, "position")
        records = await self._store.list_positions(subject.tenant_id)
        visible = tuple(
            record
            for record in records
            if evaluate(
                snapshot,
                AuthorizationRequest(
                    action=Action.POSITION_READ.value,
                    resource_type="position",
                    resource_id=record.id,
                    scope=ResourceScope(subject.tenant_id, organization_id=record.organization_id),
                ),
                ResourceAttributes(status=record.status),
            ).allowed
        )
        return _page(
            visible, limit=limit, cursor=cursor, key=lambda item: (item.business_key, item.id)
        )

    async def get_position(
        self, subject: AuthorizationSubject, position_id: UUID
    ) -> PositionRecord:
        record = await self._position(subject, position_id)
        await self._require(
            subject,
            Action.POSITION_READ,
            "position",
            record.id,
            ResourceScope(subject.tenant_id, organization_id=record.organization_id),
            ResourceAttributes(status=record.status),
        )
        return record

    async def create_position(
        self,
        subject: AuthorizationSubject,
        *,
        organization_id: UUID,
        template_id: UUID,
        template_version: int,
        business_key: str,
        reason: str,
        idempotency_key: str,
    ) -> PositionRecord:
        _business_key(business_key)
        normalized_reason = _reason(reason)
        if not await self._store.organization_exists(subject.tenant_id, organization_id):
            raise ResourceNotFound("organization not found")
        template = await self._template(subject, template_id)
        if template.status != "active" or template_version < 1:
            raise InvalidMutation("an active template and positive version are required")
        if (
            await self._store.get_template_version(subject.tenant_id, template.id, template_version)
            is None
        ):
            raise ResourceNotFound("position template version not found")
        scope = ResourceScope(subject.tenant_id, organization_id=organization_id)
        context, decision = await self._require(
            subject, Action.POSITION_MANAGE, "position", organization_id, scope
        )
        return await self._store.create_position(
            context=context,
            organization_id=organization_id,
            template_id=template.id,
            template_version=template_version,
            business_key=business_key,
            metadata=mutation_metadata(
                context,
                decision,
                Action.POSITION_MANAGE,
                idempotency_key,
                {
                    "organization_id": organization_id,
                    "template_id": template.id,
                    "template_version": template_version,
                    "business_key": business_key,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def update_position(
        self,
        subject: AuthorizationSubject,
        position_id: UUID,
        *,
        expected_version: int,
        status: str,
        reason: str,
        idempotency_key: str,
    ) -> PositionRecord:
        _status_update(expected_version, status)
        normalized_reason = _reason(reason)
        position = await self._position(subject, position_id)
        scope = ResourceScope(subject.tenant_id, organization_id=position.organization_id)
        context, decision = await self._require(
            subject,
            Action.POSITION_MANAGE,
            "position",
            position.id,
            scope,
            ResourceAttributes(status=position.status),
        )
        return await self._store.update_position(
            context=context,
            position_id=position.id,
            expected_version=expected_version,
            status=status,
            metadata=mutation_metadata(
                context,
                decision,
                Action.POSITION_MANAGE,
                idempotency_key,
                {
                    "position_id": position.id,
                    "expected_version": expected_version,
                    "status": status,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def list_digital_employees(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[DigitalEmployeeRecord]:
        snapshot = await self._list_snapshot(
            subject, Action.DIGITAL_EMPLOYEE_READ, "digital_employee"
        )
        records = await self._store.list_digital_employees(subject.tenant_id)
        visible = tuple(
            record
            for record in records
            if evaluate(
                snapshot,
                AuthorizationRequest(
                    action=Action.DIGITAL_EMPLOYEE_READ.value,
                    resource_type="digital_employee",
                    resource_id=record.id,
                    scope=ResourceScope(subject.tenant_id, organization_id=record.organization_id),
                ),
                ResourceAttributes(
                    owner_principal_id=record.owner_principal_id,
                    status=record.status,
                ),
            ).allowed
        )
        return _page(
            visible, limit=limit, cursor=cursor, key=lambda item: (item.business_key, item.id)
        )

    async def get_digital_employee(
        self, subject: AuthorizationSubject, employee_id: UUID
    ) -> DigitalEmployeeRecord:
        employee = await self._employee(subject, employee_id)
        await self._require(
            subject,
            Action.DIGITAL_EMPLOYEE_READ,
            "digital_employee",
            employee.id,
            ResourceScope(subject.tenant_id, organization_id=employee.organization_id),
            ResourceAttributes(
                owner_principal_id=employee.owner_principal_id,
                status=employee.status,
            ),
        )
        return employee

    async def create_digital_employee(
        self,
        subject: AuthorizationSubject,
        *,
        business_key: str,
        display_name: str,
        owner_principal_id: UUID,
        position_id: UUID,
        reason: str,
        idempotency_key: str,
    ) -> DigitalEmployeeRecord:
        _business_key(business_key)
        _display_name(display_name)
        normalized_reason = _reason(reason)
        position = await self._position(subject, position_id)
        if position.status != "active":
            raise InvalidMutation("digital employees require an active position")
        if not await self._store.owner_is_active_human(subject.tenant_id, owner_principal_id):
            raise ResourceNotFound("human owner not found")
        scope = ResourceScope(subject.tenant_id, organization_id=position.organization_id)
        context, decision = await self._require(
            subject,
            Action.DIGITAL_EMPLOYEE_MANAGE,
            "digital_employee",
            position.id,
            scope,
        )
        return await self._store.create_digital_employee(
            context=context,
            business_key=business_key,
            display_name=display_name,
            owner_principal_id=owner_principal_id,
            position_id=position.id,
            metadata=mutation_metadata(
                context,
                decision,
                Action.DIGITAL_EMPLOYEE_MANAGE,
                idempotency_key,
                {
                    "business_key": business_key,
                    "display_name": display_name,
                    "owner_principal_id": owner_principal_id,
                    "position_id": position.id,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def update_digital_employee(
        self,
        subject: AuthorizationSubject,
        employee_id: UUID,
        *,
        expected_version: int,
        owner_principal_id: UUID | None,
        position_id: UUID | None,
        status: str | None,
        reason: str,
        idempotency_key: str,
    ) -> DigitalEmployeeRecord:
        if expected_version < 1 or all(
            value is None for value in (owner_principal_id, position_id, status)
        ):
            raise InvalidMutation("expected_version and at least one mutable field are required")
        if status is not None and status not in {"active", "disabled"}:
            raise InvalidMutation("status must be active or disabled")
        normalized_reason = _reason(reason)
        employee = await self._employee(subject, employee_id)
        old_scope = ResourceScope(subject.tenant_id, organization_id=employee.organization_id)
        context, decision = await self._require(
            subject,
            Action.DIGITAL_EMPLOYEE_MANAGE,
            "digital_employee",
            employee.id,
            old_scope,
            ResourceAttributes(
                owner_principal_id=employee.owner_principal_id,
                status=employee.status,
            ),
        )
        if owner_principal_id is not None and not await self._store.owner_is_active_human(
            subject.tenant_id, owner_principal_id
        ):
            raise ResourceNotFound("human owner not found")
        if position_id is not None:
            position = await self._position(subject, position_id)
            if position.status != "active":
                raise InvalidMutation("digital employees require an active position")
            if position.organization_id != employee.organization_id:
                await self._require(
                    subject,
                    Action.DIGITAL_EMPLOYEE_MANAGE,
                    "digital_employee",
                    position.id,
                    ResourceScope(
                        subject.tenant_id,
                        organization_id=position.organization_id,
                    ),
                )
        return await self._store.update_digital_employee(
            context=context,
            employee_id=employee.id,
            expected_version=expected_version,
            owner_principal_id=owner_principal_id,
            position_id=position_id,
            status=status,
            metadata=mutation_metadata(
                context,
                decision,
                Action.DIGITAL_EMPLOYEE_MANAGE,
                idempotency_key,
                {
                    "employee_id": employee.id,
                    "expected_version": expected_version,
                    "owner_principal_id": owner_principal_id,
                    "position_id": position_id,
                    "status": status,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def _template(
        self, subject: AuthorizationSubject, template_id: UUID
    ) -> PositionTemplateRecord:
        record = await self._store.get_template(subject.tenant_id, template_id)
        if record is None:
            raise ResourceNotFound("position template not found")
        return record

    async def _position(self, subject: AuthorizationSubject, position_id: UUID) -> PositionRecord:
        record = await self._store.get_position(subject.tenant_id, position_id)
        if record is None:
            raise ResourceNotFound("position not found")
        return record

    async def _employee(
        self, subject: AuthorizationSubject, employee_id: UUID
    ) -> DigitalEmployeeRecord:
        record = await self._store.get_digital_employee(subject.tenant_id, employee_id)
        if record is None:
            raise ResourceNotFound("digital employee not found")
        return record

    async def _require(
        self,
        subject: AuthorizationSubject,
        action: Action,
        resource_type: str,
        resource_id: UUID | None,
        scope: ResourceScope,
        resource: ResourceAttributes | None = None,
    ) -> tuple[ActorContext, AuthorizationDecision]:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action=action.value,
                resource_type=resource_type,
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

    async def _list_snapshot(
        self, subject: AuthorizationSubject, action: Action, resource_type: str
    ) -> AuthorizationSnapshot:
        snapshot, decision = await self._authorization.authorize_with_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action=action.value,
                resource_type=resource_type,
                resource_id=None,
                scope=ResourceScope(subject.tenant_id),
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if snapshot is None or not decision.allowed:
            raise AuthorizationDenied("the requested action is not allowed")
        return snapshot


def _template_document(
    name: str, responsibilities: Sequence[str], schema_version: int
) -> tuple[tuple[str, ...], str]:
    if not name.strip() or len(name) > 256:
        raise InvalidMutation("name must be non-blank and at most 256 characters")
    normalized = tuple(item.strip() for item in responsibilities)
    if (
        schema_version != 1
        or not normalized
        or len(normalized) > 64
        or len(normalized) != len(set(normalized))
        or any(not item or len(item) > 512 for item in normalized)
    ):
        raise InvalidMutation("responsibilities require schema 1 and 1-64 unique text items")
    document = {
        "name": name,
        "responsibilities": normalized,
        "schema_version": schema_version,
    }
    encoded = json.dumps(document, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return normalized, hashlib.sha256(encoded.encode()).hexdigest()


def _business_key(value: str) -> None:
    if not value or value != value.strip() or len(value) > 128:
        raise InvalidMutation("business_key must be trimmed and at most 128 characters")


def _display_name(value: str) -> None:
    if not value.strip() or len(value) > 256:
        raise InvalidMutation("display_name must be non-blank and at most 256 characters")


def _status_update(expected_version: int, status: str) -> None:
    if expected_version < 1 or status not in {"active", "disabled"}:
        raise InvalidMutation("expected_version and a valid status are required")


def _reason(value: str) -> str:
    normalized = value.strip()
    if not normalized or len(normalized) > 512:
        raise InvalidMutation("reason must be non-blank and at most 512 characters")
    return normalized


def _page[RecordT](
    records: tuple[RecordT, ...],
    *,
    limit: int,
    cursor: str | None,
    key: Callable[[RecordT], tuple[str, UUID]],
) -> Page[RecordT]:
    if limit < 1 or limit > 100:
        raise InvalidCursor("limit must be between 1 and 100")
    ordered = tuple(sorted(records, key=key))
    start = 0
    if cursor is not None:
        cursor_id = _decode_cursor(cursor)
        for index, record in enumerate(ordered):
            if key(record)[1] == cursor_id:
                start = index + 1
                break
        else:
            raise InvalidCursor("cursor is invalid for the authorized result set")
    items = ordered[start : start + limit]
    next_cursor = None
    if start + limit < len(ordered) and items:
        next_cursor = base64.urlsafe_b64encode(key(items[-1])[1].bytes).rstrip(b"=").decode()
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
