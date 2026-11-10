"""Fresh snapshot/query composition with explicit SQL ports; real PG equivalence is separate."""

from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_application import AuthenticationMethod, AuthorizationSnapshot, ScopeType
from gridcrew_application.policy import policy_checksum
from gridcrew_domain import ActorType
from gridcrew_persistence.authorization import SqlAuthorizationReader, _authorization_statement
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class SnapshotPort:
    def __init__(self) -> None:
        self.rows: dict[tuple[UUID, UUID], list[dict[str, Any]]] = {}
        self.calls: list[tuple[Any, dict[str, Any]]] = []

    def __call__(self) -> "SnapshotPort":
        return self

    async def __aenter__(self) -> "SnapshotPort":
        return self

    async def __aexit__(self, *args: Any) -> None:
        pass

    async def execute(self, statement: Any, parameters: dict[str, Any]) -> Any:
        self.calls.append((statement, dict(parameters)))
        rows = self.rows.get(
            (parameters["authorization_tenant_id"], parameters["authorization_principal_id"]), []
        )

        class Result:
            def mappings(self) -> "Result":
                return self

            def all(self) -> list[dict[str, Any]]:
                return list(rows)

        return Result()

    def reader(self) -> SqlAuthorizationReader:
        return SqlAuthorizationReader(cast(async_sessionmaker[AsyncSession], self))


def member(identity: int = 3) -> dict[str, Any]:
    return {"kind": 0, "record_id": UUID(int=identity)}


def grant(number: int, scope: str, *, effect: str = "allow", **values: Any) -> dict[str, Any]:
    actions = ["execution:read"]
    return {
        "kind": 1,
        "record_id": UUID(int=number),
        "policy_id": UUID(int=number + 100),
        "version": 1,
        "effect": effect,
        "actions": actions,
        "conditions": {},
        "schema_version": 1,
        "checksum": policy_checksum(effect=effect, actions=actions, conditions={}),
        "scope_type": scope,
        "organization_id": None,
        "workspace_id": None,
        "system_key": "custom",
        "policy_key": "custom-policy",
        **values,
    }


async def load(
    port: SnapshotPort, *, tenant: int = 1, principal: int = 2
) -> AuthorizationSnapshot | None:
    return await port.reader().load(
        principal_id=UUID(int=principal),
        actor_type=ActorType.SERVICE,
        authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
        tenant_id=UUID(int=tenant),
        correlation_id="synthetic-query-composition",
        trace_id="1234567890abcdef1234567890abcdef",
    )


async def test_reused_sql_expression_still_reads_revoked_grants_and_membership() -> None:
    port = SnapshotPort()
    key = UUID(int=1), UUID(int=2)
    port.rows[key] = [member(), grant(5, "tenant")]
    before = await load(port)
    assert before is not None and before.grants[0].effect == "allow"
    port.rows[key] = [member(), grant(5, "tenant", effect="deny")]
    after = await load(port)
    assert after is not None and after.grants[0].effect == "deny"
    assert before.grants[0].effect == "allow" and before != after
    del port.rows[key]
    assert await load(port) is None
    assert len(port.calls) == 3
    assert all(statement is port.calls[0][0] for statement, _ in port.calls)


async def test_subjects_and_tenants_are_bound_fresh_without_retaining_their_values() -> None:
    port = SnapshotPort()
    port.rows[UUID(int=1), UUID(int=2)] = [member(3)]
    port.rows[UUID(int=11), UUID(int=12)] = [member(13)]
    first, second = await load(port), await load(port, tenant=11, principal=12)
    assert first is not None and second is not None
    assert (first.context.tenant_id, first.context.principal_id, first.context.membership_id) == (
        UUID(int=1),
        UUID(int=2),
        UUID(int=3),
    )
    assert (
        second.context.tenant_id,
        second.context.principal_id,
        second.context.membership_id,
    ) == (UUID(int=11), UUID(int=12), UUID(int=13))
    assert port.calls[0][0] is port.calls[1][0]
    assert port.calls[0][1] != port.calls[1][1]
    parameters = port.calls[0][0].compile(dialect=postgresql.dialect()).params  # type: ignore[no-untyped-call]
    assert parameters["authorization_principal_id"] is None
    assert parameters["authorization_tenant_id"] is None


async def test_scope_expansion_order_and_automatic_baselines_remain_complete() -> None:
    port = SnapshotPort()
    orgs = [UUID(int=n) for n in (20, 21, 22, 23)]
    spaces = [UUID(int=n) for n in (30, 31, 32, 33)]
    port.rows[UUID(int=1), UUID(int=2)] = [
        member(),
        grant(9, "workspace", workspace_id=spaces[3]),
        grant(7, "organization", organization_id=orgs[0]),
        grant(8, "tenant", system_key="member", policy_key="member-baseline"),
        *[
            {"kind": 2, "record_id": identity, "organization_id": parent}
            for identity, parent in zip(orgs, [None, orgs[0], orgs[1], None], strict=True)
        ],
        *[
            {"kind": 3, "record_id": identity, "organization_id": parent}
            for identity, parent in zip(spaces, orgs, strict=True)
        ],
    ]
    snapshot = await load(port)
    assert snapshot is not None
    assert [g.policy_id for g in snapshot.grants] == [UUID(int=n) for n in (107, 108, 109)]
    organization, tenant, workspace = snapshot.grants
    assert organization.scope_type is ScopeType.ORGANIZATION
    assert organization.organization_scope == frozenset(orgs[:3])
    assert organization.workspace_scope == frozenset(spaces[:3])
    assert (
        tenant.automatic_baseline and not tenant.organization_scope and not tenant.workspace_scope
    )
    assert workspace.workspace_scope == frozenset({spaces[3]})
    assert snapshot.context.organization_scope == frozenset(orgs[:3])
    assert snapshot.context.workspace_scope == frozenset(spaces)
    assert snapshot.context.policy_versions == tuple(sorted(g.reference for g in snapshot.grants))


@pytest.mark.parametrize("actor_type", list(ActorType))
def test_one_statement_keeps_active_subject_and_tenant_filters(actor_type: ActorType) -> None:
    compiled = _authorization_statement(actor_type).compile(
        dialect=postgresql.dialect()  # type: ignore[no-untyped-call]
    )
    sql = str(compiled)
    assert sql.startswith("WITH valid_authorization_membership AS")
    assert "tenant_memberships.principal_id = %(authorization_principal_id)s" in sql
    assert "tenant_memberships.tenant_id = %(authorization_tenant_id)s" in sql
    assert "principals.actor_type" in sql and actor_type.value in compiled.params.values()
    assert list(compiled.params.values()).count("active") >= 5
    assert ("service_identities" in sql) is (actor_type is ActorType.SERVICE)
    assert ("digital_employees" in sql) is (actor_type is ActorType.DIGITAL_EMPLOYEE)
    assert "valid_authorization_membership.tenant_id = organizations.tenant_id" in sql
    assert "valid_authorization_membership.tenant_id = workspaces.tenant_id" in sql
