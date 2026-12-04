"""Software authorization ordering; real HTTP/SQL coverage is in the S8 matrix."""

from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
    Page,
    PolicyGrant,
    ResourceNotFound,
    ScopeType,
    TaskRecord,
    TaskService,
    TaskStore,
    TaskTimelineRecord,
    policy_checksum,
)
from gridcrew_application.policy import AuthorizationReader, SecurityAuditWriter
from gridcrew_domain import ActorType


@pytest.mark.parametrize(
    "mode", ["allowed", "no_task_read", "no_execution_read", "outside", "other_tenant"]
)
async def test_timeline_requires_both_actions_before_store_query(mode: str) -> None:
    tenant, principal, organization, workspace, task_id = (uuid4() for _ in range(5))
    record = TaskRecord(
        id=task_id,
        tenant_id=tenant,
        organization_id=organization,
        workspace_id=workspace,
        business_key="timeline-unit",
        requester_principal_id=principal,
        owner_principal_id=principal,
        employee_release_id=uuid4(),
        goal="local contract",
        risk_level="low",
        input_manifest={},
        input_digest="a" * 64,
        version=1,
        created_at=datetime.now(UTC),
        dispatch_id=uuid4(),
        dispatch_status="pending",
        inputs=(),
        deliverables=(),
        execution=None,
    )
    context = ActorContext(
        principal_id=principal,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=uuid4() if mode == "other_tenant" else tenant,
        membership_id=uuid4(),
        correlation_id="timeline-unit",
        trace_id="b" * 32,
    )
    actions = tuple(
        action
        for action in ("task:read", "execution:read")
        if action
        != {
            "no_task_read": "task:read",
            "no_execution_read": "execution:read",
        }.get(mode)
    )
    grant = PolicyGrant(
        policy_id=uuid4(),
        version=1,
        effect="allow",
        actions=actions,
        conditions={},
        schema_version=1,
        checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
        scope_type=ScopeType.WORKSPACE,
        workspace_scope=frozenset({uuid4() if mode == "outside" else workspace}),
    )

    class Reader:
        async def load(self, **_: object) -> AuthorizationSnapshot:
            return AuthorizationSnapshot(context, (grant,))

    class Audit:
        async def record_denial(self, **_: object) -> None:
            pass

    class Store:
        calls = 0

        async def get_task(self, tenant_id: UUID, requested: UUID) -> TaskRecord | None:
            return record if tenant_id == tenant and requested == task_id else None

        async def list_timeline(
            self,
            tenant_id: UUID,
            requested: UUID,
            *,
            limit: int,
            cursor: str | None,
        ) -> Page[TaskTimelineRecord]:
            self.calls += 1
            assert (tenant_id, requested, limit, cursor) == (tenant, task_id, 10, None)
            return Page(items=(), total=0, next_cursor=None)

    store = Store()
    service = TaskService(
        AuthorizationService(
            cast(AuthorizationReader, Reader()), cast(SecurityAuditWriter, Audit())
        ),
        cast(TaskStore, store),
        environment="test",
    )
    subject = AuthorizationSubject(
        principal_id=principal,
        actor_type=context.actor_type,
        authentication_method=context.authentication_method,
        tenant_id=context.tenant_id,
        source_fingerprint="timeline-unit",
        correlation_id=context.correlation_id,
        trace_id=context.trace_id,
    )
    if mode == "allowed":
        assert (await service.list_timeline(subject, task_id, limit=10, cursor=None)).total == 0
        assert store.calls == 1
    else:
        error = ResourceNotFound if mode == "other_tenant" else AuthorizationDenied
        with pytest.raises(error):
            await service.list_timeline(subject, task_id, limit=10, cursor=None)
        assert store.calls == 0
