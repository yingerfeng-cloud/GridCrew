"""Authorized M1 tenant, organization, and workspace use cases."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from gridcrew_domain import ActorType

from gridcrew_application.authorization import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationRequest,
    ResourceScope,
)
from gridcrew_application.policy import (
    Action,
    AuthorizationService,
    AuthorizationSnapshot,
    evaluate,
)


class PlatformApplicationError(Exception):
    code = "GC-PLATFORM-ERROR"
    status_code = 500


class AuthorizationDenied(PlatformApplicationError):
    code = "GC-AUTHZ-DENIED"
    status_code = 403


class ResourceNotFound(PlatformApplicationError):
    code = "GC-RESOURCE-NOT-FOUND"
    status_code = 404


class VersionConflict(PlatformApplicationError):
    code = "GC-CONFLICT-VERSION"
    status_code = 409


class IdempotencyConflict(PlatformApplicationError):
    code = "GC-CONFLICT-IDEMPOTENCY"
    status_code = 409


class InvalidCursor(PlatformApplicationError):
    code = "GC-VALIDATION-CURSOR"
    status_code = 422


class InvalidMutation(PlatformApplicationError):
    code = "GC-VALIDATION-MUTATION"
    status_code = 422


class ResourceConflict(PlatformApplicationError):
    code = "GC-CONFLICT-RESOURCE"
    status_code = 409


@dataclass(frozen=True, slots=True)
class AuthorizationSubject:
    principal_id: UUID
    actor_type: ActorType
    authentication_method: AuthenticationMethod
    tenant_id: UUID
    source_fingerprint: str
    correlation_id: str
    trace_id: str
    trace_parent: str | None = None


@dataclass(frozen=True, slots=True)
class TenantRecord:
    id: UUID
    business_key: str
    name: str
    status: str
    version: int


@dataclass(frozen=True, slots=True)
class OrganizationRecord:
    id: UUID
    tenant_id: UUID
    business_key: str
    name: str
    parent_id: UUID | None
    status: str
    version: int


@dataclass(frozen=True, slots=True)
class WorkspaceRecord:
    id: UUID
    tenant_id: UUID
    organization_id: UUID
    business_key: str
    name: str
    status: str
    version: int


@dataclass(frozen=True, slots=True)
class Page[RecordT]:
    items: tuple[RecordT, ...]
    total: int
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class MutationMetadata:
    action: str
    idempotency_key: str
    request_digest: str
    policy_versions: tuple[str, ...]
    reason: str | None = None


class PlatformStore(Protocol):
    async def get_tenant(self, tenant_id: UUID) -> TenantRecord | None: ...

    async def update_tenant(
        self,
        *,
        context: ActorContext,
        expected_version: int,
        name: str | None,
        status: str | None,
        metadata: MutationMetadata,
    ) -> TenantRecord: ...

    async def get_organization(
        self, tenant_id: UUID, organization_id: UUID
    ) -> OrganizationRecord | None: ...

    async def list_organizations(self, tenant_id: UUID) -> tuple[OrganizationRecord, ...]: ...

    async def create_organization(
        self,
        *,
        context: ActorContext,
        business_key: str,
        name: str,
        parent_id: UUID | None,
        metadata: MutationMetadata,
    ) -> OrganizationRecord: ...

    async def update_organization(
        self,
        *,
        context: ActorContext,
        organization_id: UUID,
        expected_version: int,
        name: str | None,
        status: str | None,
        metadata: MutationMetadata,
    ) -> OrganizationRecord: ...

    async def get_workspace(
        self, tenant_id: UUID, workspace_id: UUID
    ) -> WorkspaceRecord | None: ...

    async def list_workspaces(self, tenant_id: UUID) -> tuple[WorkspaceRecord, ...]: ...

    async def create_workspace(
        self,
        *,
        context: ActorContext,
        organization_id: UUID,
        business_key: str,
        name: str,
        metadata: MutationMetadata,
    ) -> WorkspaceRecord: ...

    async def update_workspace(
        self,
        *,
        context: ActorContext,
        workspace_id: UUID,
        expected_version: int,
        name: str | None,
        status: str | None,
        metadata: MutationMetadata,
    ) -> WorkspaceRecord: ...


class PlatformService:
    def __init__(self, authorization: AuthorizationService, store: PlatformStore) -> None:
        self._authorization = authorization
        self._store = store

    async def get_tenant(self, subject: AuthorizationSubject, tenant_id: UUID) -> TenantRecord:
        record = await self._tenant(subject, tenant_id)
        await self._require(
            subject,
            action=Action.TENANT_READ,
            resource_type="tenant",
            resource_id=record.id,
            scope=ResourceScope(tenant_id=record.id),
        )
        return record

    async def update_tenant(
        self,
        subject: AuthorizationSubject,
        tenant_id: UUID,
        *,
        expected_version: int,
        name: str | None,
        status: str | None,
        idempotency_key: str,
    ) -> TenantRecord:
        _validate_update(expected_version, name, status)
        record = await self._tenant(subject, tenant_id)
        context, decision = await self._require(
            subject,
            action=Action.TENANT_UPDATE,
            resource_type="tenant",
            resource_id=record.id,
            scope=ResourceScope(tenant_id=record.id),
        )
        return await self._store.update_tenant(
            context=context,
            expected_version=expected_version,
            name=name,
            status=status,
            metadata=mutation_metadata(
                context,
                decision,
                Action.TENANT_UPDATE,
                idempotency_key,
                {"expected_version": expected_version, "name": name, "status": status},
            ),
        )

    async def list_organizations(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[OrganizationRecord]:
        snapshot = await self._trusted_snapshot(subject)
        records = await self._store.list_organizations(subject.tenant_id)
        authorized = tuple(
            record
            for record in records
            if evaluate(
                snapshot,
                AuthorizationRequest(
                    action=Action.ORGANIZATION_READ.value,
                    resource_type="organization",
                    resource_id=record.id,
                    scope=ResourceScope(
                        tenant_id=record.tenant_id,
                        organization_id=record.id,
                    ),
                ),
            ).allowed
        )
        return _page(authorized, limit=limit, cursor=cursor)

    async def get_organization(
        self, subject: AuthorizationSubject, organization_id: UUID
    ) -> OrganizationRecord:
        record = await self._organization(subject, organization_id)
        await self._require(
            subject,
            action=Action.ORGANIZATION_READ,
            resource_type="organization",
            resource_id=record.id,
            scope=ResourceScope(
                tenant_id=record.tenant_id,
                organization_id=record.id,
            ),
        )
        return record

    async def create_organization(
        self,
        subject: AuthorizationSubject,
        *,
        business_key: str,
        name: str,
        parent_id: UUID | None,
        idempotency_key: str,
    ) -> OrganizationRecord:
        _validate_create(business_key, name)
        if parent_id is not None:
            await self._organization(subject, parent_id)
        context, decision = await self._require(
            subject,
            action=Action.ORGANIZATION_CREATE,
            resource_type="organization",
            resource_id=parent_id,
            scope=ResourceScope(
                tenant_id=subject.tenant_id,
                organization_id=parent_id,
            ),
        )
        return await self._store.create_organization(
            context=context,
            business_key=business_key,
            name=name,
            parent_id=parent_id,
            metadata=mutation_metadata(
                context,
                decision,
                Action.ORGANIZATION_CREATE,
                idempotency_key,
                {"business_key": business_key, "name": name, "parent_id": parent_id},
            ),
        )

    async def update_organization(
        self,
        subject: AuthorizationSubject,
        organization_id: UUID,
        *,
        expected_version: int,
        name: str | None,
        status: str | None,
        idempotency_key: str,
    ) -> OrganizationRecord:
        _validate_update(expected_version, name, status)
        record = await self._organization(subject, organization_id)
        context, decision = await self._require(
            subject,
            action=Action.ORGANIZATION_UPDATE,
            resource_type="organization",
            resource_id=record.id,
            scope=ResourceScope(
                tenant_id=record.tenant_id,
                organization_id=record.id,
            ),
        )
        return await self._store.update_organization(
            context=context,
            organization_id=organization_id,
            expected_version=expected_version,
            name=name,
            status=status,
            metadata=mutation_metadata(
                context,
                decision,
                Action.ORGANIZATION_UPDATE,
                idempotency_key,
                {
                    "organization_id": organization_id,
                    "expected_version": expected_version,
                    "name": name,
                    "status": status,
                },
            ),
        )

    async def list_workspaces(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[WorkspaceRecord]:
        snapshot = await self._trusted_snapshot(subject)
        records = await self._store.list_workspaces(subject.tenant_id)
        authorized = tuple(
            record
            for record in records
            if evaluate(
                snapshot,
                AuthorizationRequest(
                    action=Action.WORKSPACE_READ.value,
                    resource_type="workspace",
                    resource_id=record.id,
                    scope=ResourceScope(
                        tenant_id=record.tenant_id,
                        organization_id=record.organization_id,
                        workspace_id=record.id,
                    ),
                ),
            ).allowed
        )
        return _page(authorized, limit=limit, cursor=cursor)

    async def get_workspace(
        self, subject: AuthorizationSubject, workspace_id: UUID
    ) -> WorkspaceRecord:
        record = await self._workspace(subject, workspace_id)
        await self._require(
            subject,
            action=Action.WORKSPACE_READ,
            resource_type="workspace",
            resource_id=record.id,
            scope=ResourceScope(
                tenant_id=record.tenant_id,
                organization_id=record.organization_id,
                workspace_id=record.id,
            ),
        )
        return record

    async def create_workspace(
        self,
        subject: AuthorizationSubject,
        *,
        organization_id: UUID,
        business_key: str,
        name: str,
        idempotency_key: str,
    ) -> WorkspaceRecord:
        _validate_create(business_key, name)
        organization = await self._organization(subject, organization_id)
        context, decision = await self._require(
            subject,
            action=Action.WORKSPACE_CREATE,
            resource_type="workspace",
            resource_id=None,
            scope=ResourceScope(
                tenant_id=subject.tenant_id,
                organization_id=organization.id,
            ),
        )
        return await self._store.create_workspace(
            context=context,
            organization_id=organization.id,
            business_key=business_key,
            name=name,
            metadata=mutation_metadata(
                context,
                decision,
                Action.WORKSPACE_CREATE,
                idempotency_key,
                {
                    "organization_id": organization.id,
                    "business_key": business_key,
                    "name": name,
                },
            ),
        )

    async def update_workspace(
        self,
        subject: AuthorizationSubject,
        workspace_id: UUID,
        *,
        expected_version: int,
        name: str | None,
        status: str | None,
        idempotency_key: str,
    ) -> WorkspaceRecord:
        _validate_update(expected_version, name, status)
        record = await self._workspace(subject, workspace_id)
        context, decision = await self._require(
            subject,
            action=Action.WORKSPACE_UPDATE,
            resource_type="workspace",
            resource_id=record.id,
            scope=ResourceScope(
                tenant_id=record.tenant_id,
                organization_id=record.organization_id,
                workspace_id=record.id,
            ),
        )
        return await self._store.update_workspace(
            context=context,
            workspace_id=workspace_id,
            expected_version=expected_version,
            name=name,
            status=status,
            metadata=mutation_metadata(
                context,
                decision,
                Action.WORKSPACE_UPDATE,
                idempotency_key,
                {
                    "workspace_id": workspace_id,
                    "expected_version": expected_version,
                    "name": name,
                    "status": status,
                },
            ),
        )

    async def _tenant(self, subject: AuthorizationSubject, tenant_id: UUID) -> TenantRecord:
        if tenant_id != subject.tenant_id:
            raise ResourceNotFound("tenant not found")
        record = await self._store.get_tenant(subject.tenant_id)
        if record is None:
            raise ResourceNotFound("tenant not found")
        return record

    async def _organization(
        self, subject: AuthorizationSubject, organization_id: UUID
    ) -> OrganizationRecord:
        record = await self._store.get_organization(subject.tenant_id, organization_id)
        if record is None:
            raise ResourceNotFound("organization not found")
        return record

    async def _workspace(
        self, subject: AuthorizationSubject, workspace_id: UUID
    ) -> WorkspaceRecord:
        record = await self._store.get_workspace(subject.tenant_id, workspace_id)
        if record is None:
            raise ResourceNotFound("workspace not found")
        return record

    async def _require(
        self,
        subject: AuthorizationSubject,
        *,
        action: Action,
        resource_type: str,
        resource_id: UUID | None,
        scope: ResourceScope,
    ) -> tuple[ActorContext, AuthorizationDecision]:
        snapshot, decision = await self._require_snapshot(
            subject,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            scope=scope,
        )
        return snapshot.context, decision

    async def _trusted_snapshot(self, subject: AuthorizationSubject) -> AuthorizationSnapshot:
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
        return snapshot

    async def _require_snapshot(
        self,
        subject: AuthorizationSubject,
        *,
        action: Action,
        resource_type: str,
        resource_id: UUID | None,
        scope: ResourceScope,
    ) -> tuple[AuthorizationSnapshot, AuthorizationDecision]:
        snapshot, decision = await self._authorization.authorize_with_snapshot(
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
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if snapshot is None or not decision.allowed:
            raise AuthorizationDenied("the requested action is not allowed")
        return snapshot, decision


def mutation_metadata(
    context: ActorContext,
    decision: AuthorizationDecision,
    action: Action,
    idempotency_key: str,
    payload: dict[str, object],
    *,
    reason: str | None = None,
) -> MutationMetadata:
    normalized_key = idempotency_key.strip()
    if not normalized_key or len(normalized_key) > 128:
        raise InvalidMutation("a valid Idempotency-Key is required")
    normalized = json.dumps(payload, default=str, separators=(",", ":"), sort_keys=True)
    request_digest = hashlib.sha256(normalized.encode()).hexdigest()
    bound_key = hashlib.sha256(
        f"{context.tenant_id}:{context.principal_id}:{action.value}:{normalized_key}".encode()
    ).hexdigest()
    return MutationMetadata(
        action=action.value,
        idempotency_key=bound_key,
        request_digest=request_digest,
        policy_versions=decision.policy_versions,
        reason=reason,
    )


def _page[RecordT: TenantRecord | OrganizationRecord | WorkspaceRecord](
    records: tuple[RecordT, ...], *, limit: int, cursor: str | None
) -> Page[RecordT]:
    if limit < 1 or limit > 100:
        raise InvalidCursor("limit must be between 1 and 100")
    ordered = tuple(sorted(records, key=lambda item: (item.business_key, item.id)))
    start = 0
    if cursor is not None:
        cursor_id = _decode_cursor(cursor)
        for index, record in enumerate(ordered):
            if record.id == cursor_id:
                start = index + 1
                break
        else:
            raise InvalidCursor("cursor is invalid for the authorized result set")
    page_items = ordered[start : start + limit]
    next_cursor = None
    if start + limit < len(ordered) and page_items:
        next_cursor = _encode_cursor(page_items[-1].id)
    return Page(items=page_items, total=len(ordered), next_cursor=next_cursor)


def _encode_cursor(object_id: UUID) -> str:
    return base64.urlsafe_b64encode(object_id.bytes).rstrip(b"=").decode("ascii")


def _decode_cursor(value: str) -> UUID:
    try:
        padding = "=" * (-len(value) % 4)
        raw = base64.b64decode(value + padding, altchars=b"-_", validate=True)
        if len(raw) != 16:
            raise ValueError("wrong cursor length")
        return UUID(bytes=raw)
    except (ValueError, TypeError) as error:
        raise InvalidCursor("cursor is invalid") from error


def _validate_create(business_key: str, name: str) -> None:
    if not business_key or business_key != business_key.strip() or len(business_key) > 128:
        raise InvalidMutation("business_key must be trimmed and at most 128 characters")
    if not name.strip() or len(name) > 256:
        raise InvalidMutation("name must be non-blank and at most 256 characters")


def _validate_update(expected_version: int, name: str | None, status: str | None) -> None:
    if expected_version < 1:
        raise InvalidMutation("expected_version must be at least 1")
    if name is None and status is None:
        raise InvalidMutation("at least one mutable field is required")
    if name is not None and (not name.strip() or len(name) > 256):
        raise InvalidMutation("name must be non-blank and at most 256 characters")
    if status is not None and status not in {"active", "disabled"}:
        raise InvalidMutation("status must be active or disabled")
