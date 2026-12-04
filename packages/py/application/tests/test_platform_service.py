from __future__ import annotations

import base64
from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    Action,
    ActorContext,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
    InvalidCursor,
    OrganizationRecord,
    PlatformService,
    PlatformStore,
    PolicyGrant,
    ScopeType,
    WorkspaceRecord,
    policy_checksum,
)
from gridcrew_application.policy import AuthorizationReader, SecurityAuditWriter
from gridcrew_domain import ActorType


class Reader:
    def __init__(self, snapshot: AuthorizationSnapshot) -> None:
        self.snapshot = snapshot

    async def load(self, **_: object) -> AuthorizationSnapshot:
        return self.snapshot


class AuditWriter:
    def __init__(self) -> None:
        self.categories: list[str] = []

    async def record_denial(self, *, category: str, **_: object) -> None:
        self.categories.append(category)


class Store:
    def __init__(
        self,
        organizations: tuple[OrganizationRecord, ...],
        workspaces: tuple[WorkspaceRecord, ...],
    ) -> None:
        self.organizations = organizations
        self.workspaces = workspaces

    async def list_organizations(self, _: UUID) -> tuple[OrganizationRecord, ...]:
        return self.organizations

    async def list_workspaces(self, _: UUID) -> tuple[WorkspaceRecord, ...]:
        return self.workspaces


def scoped_service() -> tuple[
    PlatformService,
    AuthorizationSubject,
    tuple[OrganizationRecord, OrganizationRecord, OrganizationRecord],
]:
    tenant_id = uuid4()
    principal_id = uuid4()
    allowed_a = OrganizationRecord(
        id=uuid4(),
        tenant_id=tenant_id,
        business_key="a",
        name="Allowed A",
        parent_id=None,
        status="active",
        version=1,
    )
    unauthorized = OrganizationRecord(
        id=uuid4(),
        tenant_id=tenant_id,
        business_key="b",
        name="Unauthorized",
        parent_id=None,
        status="active",
        version=1,
    )
    allowed_c = OrganizationRecord(
        id=uuid4(),
        tenant_id=tenant_id,
        business_key="c",
        name="Allowed C",
        parent_id=None,
        status="active",
        version=1,
    )
    context = ActorContext(
        principal_id=principal_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id,
        membership_id=uuid4(),
        organization_scope=frozenset({allowed_a.id, allowed_c.id}),
        correlation_id="list-test",
        trace_id="1" * 32,
    )
    actions = (Action.ORGANIZATION_READ.value,)
    conditions = {"organization": "assignment"}
    grant = PolicyGrant(
        policy_id=uuid4(),
        version=1,
        effect="allow",
        actions=actions,
        conditions=conditions,
        schema_version=1,
        checksum=policy_checksum(effect="allow", actions=actions, conditions=conditions),
        scope_type=ScopeType.ORGANIZATION,
        organization_scope=context.organization_scope,
    )
    authorization = AuthorizationService(
        cast(AuthorizationReader, Reader(AuthorizationSnapshot(context, (grant,)))),
        cast(SecurityAuditWriter, AuditWriter()),
    )
    service = PlatformService(
        authorization,
        cast(PlatformStore, Store((allowed_a, unauthorized, allowed_c), ())),
    )
    subject = AuthorizationSubject(
        principal_id=principal_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id,
        source_fingerprint="test",
        correlation_id="list-test",
        trace_id="1" * 32,
    )
    return service, subject, (allowed_a, unauthorized, allowed_c)


async def test_list_filters_before_count_and_cursor() -> None:
    service, subject, records = scoped_service()

    first = await service.list_organizations(subject, limit=1, cursor=None)
    second = await service.list_organizations(subject, limit=1, cursor=first.next_cursor)

    assert [item.id for item in first.items] == [records[0].id]
    assert first.total == 2
    assert first.next_cursor is not None
    assert [item.id for item in second.items] == [records[2].id]
    assert second.total == 2
    assert second.next_cursor is None


async def test_list_rejects_cursor_for_an_unauthorized_record() -> None:
    service, subject, records = scoped_service()
    unauthorized_cursor = base64.urlsafe_b64encode(records[1].id.bytes).rstrip(b"=").decode()

    with pytest.raises(InvalidCursor, match="authorized result set"):
        await service.list_organizations(subject, limit=10, cursor=unauthorized_cursor)
