"""Actual authorization calculation with explicit storage doubles, not native OIDC/PG."""

from dataclasses import replace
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
    InvalidMutation,
    PolicyGrant,
    ResourceNotFound,
    ScopeType,
    TaskRecord,
    TaskService,
    TaskStore,
    policy_checksum,
)
from gridcrew_application.model_call_queries import TaskModelCallService, TaskModelCallStore
from gridcrew_application.policy import AuthorizationReader, SecurityAuditWriter
from gridcrew_contracts.model_call_views import TaskModelCallList, TaskModelReceiptList
from gridcrew_domain import ActorType


class Fixture:
    def __init__(self, mode: str) -> None:
        self.tenant, self.task, self.call, principal, org, space = (uuid4() for _ in range(6))
        self.record = TaskRecord(
            id=self.task,
            tenant_id=self.tenant,
            business_key="model-history-software",
            organization_id=org,
            workspace_id=space,
            requester_principal_id=principal,
            owner_principal_id=uuid4() if mode == "not_owner" else principal,
            employee_release_id=uuid4(),
            goal="synthetic",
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
        self.context = ActorContext(
            principal,
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            uuid4() if mode == "other_tenant" else self.tenant,
            uuid4(),
            correlation_id="software",
            trace_id="a" * 32,
        )
        actions = tuple(
            a
            for a in ("task:read", "execution:read", "model_call:read", "model_cost:read")
            if a
            != {
                "no_task_read": "task:read",
                "no_execution_read": "execution:read",
                "no_model_call_read": "model_call:read",
                "no_model_cost_read": "model_cost:read",
            }.get(mode)
        )
        conditions = {"resource_owner": "actor"} if mode == "not_owner" else {}
        scope = (
            ScopeType.TENANT
            if mode == "tenant"
            else ScopeType.ORGANIZATION
            if mode in {"org", "other_org"}
            else ScopeType.WORKSPACE
        )
        self.grants: tuple[PolicyGrant, ...] = (
            PolicyGrant(
                uuid4(),
                1,
                "allow",
                actions,
                conditions,
                1,
                policy_checksum(effect="allow", actions=actions, conditions=conditions),
                scope,
                organization_scope=frozenset({uuid4() if mode == "other_org" else org}),
                workspace_scope=frozenset({uuid4() if mode in {"outside", "other_org"} else space}),
                automatic_baseline=mode == "automatic_baseline",
            ),
        )
        self.subject = AuthorizationSubject(
            principal,
            self.context.actor_type,
            self.context.authentication_method,
            self.context.tenant_id,
            "software",
            "software",
            "a" * 32,
        )
        auth = AuthorizationService(
            cast(AuthorizationReader, self), cast(SecurityAuditWriter, self)
        )
        self.queries = 0
        self.service = TaskModelCallService(
            auth,
            TaskService(auth, cast(TaskStore, self), environment="test"),
            cast(TaskModelCallStore, self),
        )

    async def load(self, **_: object) -> AuthorizationSnapshot:
        return AuthorizationSnapshot(self.context, self.grants)

    async def record_denial(self, **_: object) -> None:
        pass

    async def get_task(self, tenant: UUID, task: UUID) -> TaskRecord | None:
        return self.record if tenant == self.tenant and task == self.task else None

    async def calls(
        self, tenant: UUID, task: UUID, limit: int, cursor: UUID | None
    ) -> TaskModelCallList:
        self.queries += 1
        assert (tenant, task, limit, cursor) == (self.tenant, self.task, 20, None)
        return TaskModelCallList(tenant_id=tenant, task_id=task, items=())

    async def receipts(
        self, tenant: UUID, task: UUID, call: UUID, limit: int, cursor: UUID | None
    ) -> TaskModelReceiptList:
        self.queries += 1
        assert (tenant, task, call, limit, cursor) == (self.tenant, self.task, self.call, 20, None)
        return TaskModelReceiptList(tenant_id=tenant, task_id=task, call_id=call, items=())

    async def read(self, method: str) -> object:
        if method == "calls":
            return await self.service.calls(self.subject, self.task)
        return await self.service.receipts(self.subject, self.task, self.call)


@pytest.mark.parametrize("method", ["calls", "receipts"])
@pytest.mark.parametrize(
    "mode",
    [
        "tenant",
        "org",
        "workspace",
        "no_task_read",
        "no_execution_read",
        "no_model_call_read",
        "no_model_cost_read",
        "outside",
        "other_org",
        "other_tenant",
        "not_owner",
        "automatic_baseline",
    ],
)
async def test_history_rechecks_read_permissions_at_exact_task_scope_before_storage(
    method: str, mode: str
) -> None:
    fixture = Fixture(mode)
    if mode in {"tenant", "org", "workspace"} or (
        mode == "no_model_cost_read" and method == "calls"
    ):
        await fixture.read(method)
        assert fixture.queries == 1
    else:
        with pytest.raises(ResourceNotFound if mode == "other_tenant" else AuthorizationDenied):
            await fixture.read(method)
        assert fixture.queries == 0


@pytest.mark.parametrize("method", ["calls", "receipts"])
async def test_current_revocation_hides_previously_visible_history(method: str) -> None:
    f = Fixture("workspace")
    await f.read(method)
    f.grants = ()
    with pytest.raises(AuthorizationDenied):
        await f.read(method)
    assert f.queries == 1


async def test_cost_revocation_preserves_history_and_blocks_receipt_queries() -> None:
    f = Fixture("workspace")
    await f.read("receipts")
    (grant,) = f.grants
    actions = tuple(action for action in grant.actions if action != "model_cost:read")
    f.grants = (
        replace(
            grant,
            actions=actions,
            checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
        ),
    )
    await f.read("calls")
    with pytest.raises(AuthorizationDenied):
        await f.read("receipts")
    assert f.queries == 2


@pytest.mark.parametrize("value", [True, 0, 51])
async def test_direct_service_cannot_bypass_page_bound(value: int) -> None:
    f = Fixture("workspace")
    with pytest.raises(InvalidMutation):
        await f.service.calls(f.subject, f.task, value)
    assert f.queries == 0
