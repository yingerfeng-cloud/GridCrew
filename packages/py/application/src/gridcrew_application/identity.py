"""Authorized M1 principal, membership, and service-identity use cases."""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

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
from gridcrew_application.policy import Action, AuthorizationService


@dataclass(frozen=True, slots=True)
class PrincipalRecord:
    id: UUID
    actor_type: str
    display_name: str
    status: str
    version: int
    membership_status: str
    membership_version: int


@dataclass(frozen=True, slots=True)
class ScopedMembershipRecord:
    id: UUID
    tenant_id: UUID
    scope_id: UUID
    principal_id: UUID
    status: str
    version: int


@dataclass(frozen=True, slots=True)
class ServiceIdentityRecord:
    id: UUID
    tenant_id: UUID
    principal_id: UUID
    business_key: str
    display_name: str
    purpose: str
    status: str
    version: int


class IdentityStore(Protocol):
    async def list_principals(self, tenant_id: UUID) -> tuple[PrincipalRecord, ...]: ...

    async def get_principal(
        self, tenant_id: UUID, principal_id: UUID
    ) -> PrincipalRecord | None: ...

    async def update_tenant_membership(
        self,
        *,
        context: ActorContext,
        principal_id: UUID,
        expected_version: int,
        status: str,
        metadata: MutationMetadata,
    ) -> PrincipalRecord: ...

    async def get_organization(self, tenant_id: UUID, organization_id: UUID) -> bool: ...

    async def list_organization_memberships(
        self, tenant_id: UUID, organization_id: UUID
    ) -> tuple[ScopedMembershipRecord, ...]: ...

    async def create_organization_membership(
        self,
        *,
        context: ActorContext,
        organization_id: UUID,
        principal_id: UUID,
        metadata: MutationMetadata,
    ) -> ScopedMembershipRecord: ...

    async def update_organization_membership(
        self,
        *,
        context: ActorContext,
        organization_id: UUID,
        principal_id: UUID,
        expected_version: int,
        status: str,
        metadata: MutationMetadata,
    ) -> ScopedMembershipRecord: ...

    async def get_workspace_scope(self, tenant_id: UUID, workspace_id: UUID) -> UUID | None: ...

    async def list_workspace_memberships(
        self, tenant_id: UUID, workspace_id: UUID
    ) -> tuple[ScopedMembershipRecord, ...]: ...

    async def create_workspace_membership(
        self,
        *,
        context: ActorContext,
        workspace_id: UUID,
        principal_id: UUID,
        metadata: MutationMetadata,
    ) -> ScopedMembershipRecord: ...

    async def update_workspace_membership(
        self,
        *,
        context: ActorContext,
        workspace_id: UUID,
        principal_id: UUID,
        expected_version: int,
        status: str,
        metadata: MutationMetadata,
    ) -> ScopedMembershipRecord: ...

    async def list_service_identities(
        self, tenant_id: UUID
    ) -> tuple[ServiceIdentityRecord, ...]: ...

    async def get_service_identity(
        self, tenant_id: UUID, service_identity_id: UUID
    ) -> ServiceIdentityRecord | None: ...

    async def create_service_identity(
        self,
        *,
        context: ActorContext,
        issuer: str,
        subject: str,
        business_key: str,
        display_name: str,
        credential_ref: str,
        purpose: str,
        metadata: MutationMetadata,
    ) -> ServiceIdentityRecord: ...

    async def update_service_identity(
        self,
        *,
        context: ActorContext,
        service_identity_id: UUID,
        expected_version: int,
        purpose: str | None,
        status: str | None,
        metadata: MutationMetadata,
    ) -> ServiceIdentityRecord: ...


class IdentityService:
    def __init__(self, authorization: AuthorizationService, store: IdentityStore) -> None:
        self._authorization = authorization
        self._store = store

    async def list_principals(
        self,
        subject: AuthorizationSubject,
        *,
        actor_type: str | None,
        limit: int,
        cursor: str | None,
    ) -> Page[PrincipalRecord]:
        await self._require(
            subject, Action.IDENTITY_READ, "principal", None, ResourceScope(subject.tenant_id)
        )
        records = await self._store.list_principals(subject.tenant_id)
        if actor_type is not None:
            if actor_type not in {"human", "service", "digital_employee", "system"}:
                raise InvalidMutation("actor_type is invalid")
            records = tuple(record for record in records if record.actor_type == actor_type)
        return _page(
            records, limit=limit, cursor=cursor, key=lambda item: (item.display_name, item.id)
        )

    async def get_principal(
        self, subject: AuthorizationSubject, principal_id: UUID
    ) -> PrincipalRecord:
        record = await self._principal(subject, principal_id)
        await self._require(
            subject,
            Action.IDENTITY_READ,
            "principal",
            record.id,
            ResourceScope(subject.tenant_id),
        )
        return record

    async def update_principal_membership(
        self,
        subject: AuthorizationSubject,
        principal_id: UUID,
        *,
        expected_version: int,
        status: str,
        idempotency_key: str,
    ) -> PrincipalRecord:
        _validate_status_update(expected_version, status)
        record = await self._principal(subject, principal_id)
        context, decision = await self._require(
            subject,
            Action.IDENTITY_UPDATE,
            "principal",
            record.id,
            ResourceScope(subject.tenant_id),
        )
        return await self._store.update_tenant_membership(
            context=context,
            principal_id=record.id,
            expected_version=expected_version,
            status=status,
            metadata=mutation_metadata(
                context,
                decision,
                Action.IDENTITY_UPDATE,
                idempotency_key,
                {
                    "principal_id": principal_id,
                    "expected_version": expected_version,
                    "status": status,
                },
            ),
        )

    async def list_organization_memberships(
        self,
        subject: AuthorizationSubject,
        organization_id: UUID,
        *,
        limit: int,
        cursor: str | None,
    ) -> Page[ScopedMembershipRecord]:
        await self._organization(subject, organization_id)
        await self._require(
            subject,
            Action.ORGANIZATION_MEMBERSHIP_READ,
            "organization_membership",
            organization_id,
            ResourceScope(subject.tenant_id, organization_id=organization_id),
        )
        records = await self._store.list_organization_memberships(
            subject.tenant_id, organization_id
        )
        return _page(
            records, limit=limit, cursor=cursor, key=lambda item: (str(item.principal_id), item.id)
        )

    async def create_organization_membership(
        self,
        subject: AuthorizationSubject,
        organization_id: UUID,
        *,
        principal_id: UUID,
        idempotency_key: str,
    ) -> ScopedMembershipRecord:
        await self._organization(subject, organization_id)
        await self._principal(subject, principal_id, require_active=True)
        context, decision = await self._require(
            subject,
            Action.ORGANIZATION_MEMBERSHIP_MANAGE,
            "organization_membership",
            organization_id,
            ResourceScope(subject.tenant_id, organization_id=organization_id),
        )
        return await self._store.create_organization_membership(
            context=context,
            organization_id=organization_id,
            principal_id=principal_id,
            metadata=mutation_metadata(
                context,
                decision,
                Action.ORGANIZATION_MEMBERSHIP_MANAGE,
                idempotency_key,
                {"organization_id": organization_id, "principal_id": principal_id},
            ),
        )

    async def update_organization_membership(
        self,
        subject: AuthorizationSubject,
        organization_id: UUID,
        principal_id: UUID,
        *,
        expected_version: int,
        status: str,
        idempotency_key: str,
    ) -> ScopedMembershipRecord:
        _validate_status_update(expected_version, status)
        await self._organization(subject, organization_id)
        context, decision = await self._require(
            subject,
            Action.ORGANIZATION_MEMBERSHIP_MANAGE,
            "organization_membership",
            organization_id,
            ResourceScope(subject.tenant_id, organization_id=organization_id),
        )
        return await self._store.update_organization_membership(
            context=context,
            organization_id=organization_id,
            principal_id=principal_id,
            expected_version=expected_version,
            status=status,
            metadata=mutation_metadata(
                context,
                decision,
                Action.ORGANIZATION_MEMBERSHIP_MANAGE,
                idempotency_key,
                {
                    "organization_id": organization_id,
                    "principal_id": principal_id,
                    "expected_version": expected_version,
                    "status": status,
                },
            ),
        )

    async def list_workspace_memberships(
        self,
        subject: AuthorizationSubject,
        workspace_id: UUID,
        *,
        limit: int,
        cursor: str | None,
    ) -> Page[ScopedMembershipRecord]:
        organization_id = await self._workspace(subject, workspace_id)
        await self._require(
            subject,
            Action.WORKSPACE_MEMBERSHIP_READ,
            "workspace_membership",
            workspace_id,
            ResourceScope(
                subject.tenant_id, organization_id=organization_id, workspace_id=workspace_id
            ),
        )
        records = await self._store.list_workspace_memberships(subject.tenant_id, workspace_id)
        return _page(
            records, limit=limit, cursor=cursor, key=lambda item: (str(item.principal_id), item.id)
        )

    async def create_workspace_membership(
        self,
        subject: AuthorizationSubject,
        workspace_id: UUID,
        *,
        principal_id: UUID,
        idempotency_key: str,
    ) -> ScopedMembershipRecord:
        organization_id = await self._workspace(subject, workspace_id)
        await self._principal(subject, principal_id, require_active=True)
        context, decision = await self._require(
            subject,
            Action.WORKSPACE_MEMBERSHIP_MANAGE,
            "workspace_membership",
            workspace_id,
            ResourceScope(
                subject.tenant_id, organization_id=organization_id, workspace_id=workspace_id
            ),
        )
        return await self._store.create_workspace_membership(
            context=context,
            workspace_id=workspace_id,
            principal_id=principal_id,
            metadata=mutation_metadata(
                context,
                decision,
                Action.WORKSPACE_MEMBERSHIP_MANAGE,
                idempotency_key,
                {"workspace_id": workspace_id, "principal_id": principal_id},
            ),
        )

    async def update_workspace_membership(
        self,
        subject: AuthorizationSubject,
        workspace_id: UUID,
        principal_id: UUID,
        *,
        expected_version: int,
        status: str,
        idempotency_key: str,
    ) -> ScopedMembershipRecord:
        _validate_status_update(expected_version, status)
        organization_id = await self._workspace(subject, workspace_id)
        context, decision = await self._require(
            subject,
            Action.WORKSPACE_MEMBERSHIP_MANAGE,
            "workspace_membership",
            workspace_id,
            ResourceScope(
                subject.tenant_id, organization_id=organization_id, workspace_id=workspace_id
            ),
        )
        return await self._store.update_workspace_membership(
            context=context,
            workspace_id=workspace_id,
            principal_id=principal_id,
            expected_version=expected_version,
            status=status,
            metadata=mutation_metadata(
                context,
                decision,
                Action.WORKSPACE_MEMBERSHIP_MANAGE,
                idempotency_key,
                {
                    "workspace_id": workspace_id,
                    "principal_id": principal_id,
                    "expected_version": expected_version,
                    "status": status,
                },
            ),
        )

    async def list_service_identities(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[ServiceIdentityRecord]:
        await self._require(
            subject,
            Action.SERVICE_IDENTITY_READ,
            "service_identity",
            None,
            ResourceScope(subject.tenant_id),
        )
        records = await self._store.list_service_identities(subject.tenant_id)
        return _page(
            records, limit=limit, cursor=cursor, key=lambda item: (item.business_key, item.id)
        )

    async def get_service_identity(
        self, subject: AuthorizationSubject, service_identity_id: UUID
    ) -> ServiceIdentityRecord:
        record = await self._service_identity(subject, service_identity_id)
        await self._require(
            subject,
            Action.SERVICE_IDENTITY_READ,
            "service_identity",
            record.id,
            ResourceScope(subject.tenant_id),
        )
        return record

    async def create_service_identity(
        self,
        subject: AuthorizationSubject,
        *,
        issuer: str,
        external_subject: str,
        business_key: str,
        display_name: str,
        credential_ref: str,
        purpose: str,
        idempotency_key: str,
    ) -> ServiceIdentityRecord:
        _validate_service_create(
            issuer, external_subject, business_key, display_name, credential_ref, purpose
        )
        context, decision = await self._require(
            subject,
            Action.SERVICE_IDENTITY_MANAGE,
            "service_identity",
            None,
            ResourceScope(subject.tenant_id),
        )
        return await self._store.create_service_identity(
            context=context,
            issuer=issuer,
            subject=external_subject,
            business_key=business_key,
            display_name=display_name,
            credential_ref=credential_ref,
            purpose=purpose,
            metadata=mutation_metadata(
                context,
                decision,
                Action.SERVICE_IDENTITY_MANAGE,
                idempotency_key,
                {
                    "issuer": issuer,
                    "external_subject": external_subject,
                    "business_key": business_key,
                    "display_name": display_name,
                    "credential_ref": credential_ref,
                    "purpose": purpose,
                },
            ),
        )

    async def update_service_identity(
        self,
        subject: AuthorizationSubject,
        service_identity_id: UUID,
        *,
        expected_version: int,
        purpose: str | None,
        status: str | None,
        idempotency_key: str,
    ) -> ServiceIdentityRecord:
        if expected_version < 1 or (purpose is None and status is None):
            raise InvalidMutation("expected_version and at least one mutable field are required")
        if purpose is not None and (not purpose.strip() or len(purpose) > 256):
            raise InvalidMutation("purpose must be non-blank and at most 256 characters")
        if status is not None and status not in {"active", "disabled"}:
            raise InvalidMutation("status must be active or disabled")
        record = await self._service_identity(subject, service_identity_id)
        context, decision = await self._require(
            subject,
            Action.SERVICE_IDENTITY_MANAGE,
            "service_identity",
            record.id,
            ResourceScope(subject.tenant_id),
        )
        return await self._store.update_service_identity(
            context=context,
            service_identity_id=service_identity_id,
            expected_version=expected_version,
            purpose=purpose,
            status=status,
            metadata=mutation_metadata(
                context,
                decision,
                Action.SERVICE_IDENTITY_MANAGE,
                idempotency_key,
                {
                    "service_identity_id": service_identity_id,
                    "expected_version": expected_version,
                    "purpose": purpose,
                    "status": status,
                },
            ),
        )

    async def _principal(
        self, subject: AuthorizationSubject, principal_id: UUID, *, require_active: bool = False
    ) -> PrincipalRecord:
        record = await self._store.get_principal(subject.tenant_id, principal_id)
        if record is None or (require_active and record.membership_status != "active"):
            raise ResourceNotFound("principal not found")
        return record

    async def _organization(self, subject: AuthorizationSubject, organization_id: UUID) -> None:
        if not await self._store.get_organization(subject.tenant_id, organization_id):
            raise ResourceNotFound("organization not found")

    async def _workspace(self, subject: AuthorizationSubject, workspace_id: UUID) -> UUID:
        organization_id = await self._store.get_workspace_scope(subject.tenant_id, workspace_id)
        if organization_id is None:
            raise ResourceNotFound("workspace not found")
        return organization_id

    async def _service_identity(
        self, subject: AuthorizationSubject, service_identity_id: UUID
    ) -> ServiceIdentityRecord:
        record = await self._store.get_service_identity(subject.tenant_id, service_identity_id)
        if record is None:
            raise ResourceNotFound("service identity not found")
        return record

    async def _require(
        self,
        subject: AuthorizationSubject,
        action: Action,
        resource_type: str,
        resource_id: UUID | None,
        scope: ResourceScope,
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
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("the requested action is not allowed")
        return context, decision


def _validate_status_update(expected_version: int, status: str) -> None:
    if expected_version < 1 or status not in {"active", "disabled"}:
        raise InvalidMutation("expected_version and a valid status are required")


def _validate_service_create(
    issuer: str,
    external_subject: str,
    business_key: str,
    display_name: str,
    credential_ref: str,
    purpose: str,
) -> None:
    values = (
        (issuer, 512, "issuer"),
        (external_subject, 512, "external_subject"),
        (business_key, 128, "business_key"),
        (display_name, 256, "display_name"),
        (credential_ref, 512, "credential_ref"),
        (purpose, 256, "purpose"),
    )
    for value, maximum, name in values:
        if not value.strip() or len(value) > maximum:
            raise InvalidMutation(f"{name} must be non-blank and at most {maximum} characters")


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
