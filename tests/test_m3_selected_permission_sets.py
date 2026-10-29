"""Real policy SELECTs and IAM loader on owned in-memory SQLite; no original services.

The PostgreSQL JSONB column uses SQLite JSON only for this fixture's DDL. This
tests SQL predicates, fresh IAM and evaluator/capture behavior, not PG migrations.
"""

import asyncio
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
    policy_checksum,
)
from gridcrew_application.authorization_capture import capture_authorizations, record_authorization
from gridcrew_application.policy import AuthorizationService, SecurityAuditWriter
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_domain import ActorType
from gridcrew_persistence import models as m
from gridcrew_persistence import selected_permissions
from gridcrew_persistence.authorization import SqlAuthorizationReader
from gridcrew_persistence.selected_permissions import (
    require_current_actions,
    require_selected_permission_sets,
    require_selected_permissions,
)
from sqlalchemy import Table, create_engine, delete, update
from sqlalchemy.dialects.sqlite.base import SQLiteTypeCompiler
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session

ACTIONS = ("workspace:read", "connector:read", "policy:read")


class FixtureTypes(SQLiteTypeCompiler):
    def visit_JSONB(self, type_: Any, **kw: Any) -> str:
        return "JSON"


class SqlPort:
    def __init__(self, engine: Engine, queries: list[Any]) -> None:
        self.session, self.queries = Session(engine), queries
        self.after_read: Callable[[], None] | None = None

    async def __aenter__(self) -> "SqlPort":
        return self

    async def __aexit__(self, *_: object) -> None:
        self.session.close()

    async def scalar(self, statement: Any) -> Any:
        self.queries.append(statement)
        result = self.session.scalar(statement)
        hook, self.after_read = self.after_read, None
        if hook is not None:
            hook()
        return result

    async def execute(self, statement: Any) -> Any:
        self.queries.append(statement)
        return self.session.execute(statement)


@pytest.fixture
def case() -> Iterator[SimpleNamespace]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    engine.dialect.type_compiler_instance = FixtureTypes(engine.dialect)
    tables = (
        m.Principal,
        m.Tenant,
        m.TenantMembership,
        m.ServiceIdentity,
        m.Organization,
        m.Workspace,
        m.AccessRole,
        m.PermissionPolicy,
        m.PermissionPolicyVersion,
        m.RoleAssignment,
        m.RolePolicyBinding,
    )
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    m.Base.metadata.create_all(engine, tables=[cast(Table, model.__table__) for model in tables])
    tenant, actor, role = uuid4(), uuid4(), uuid4()
    with Session(engine) as session:
        session.add(m.Principal(id=actor, actor_type="service", display_name="fixture"))
        session.flush()
        session.add(
            m.Tenant(
                id=tenant,
                business_key="fixture",
                name="fixture",
                created_by=actor,
                updated_by=actor,
            )
        )
        session.flush()
        session.add(
            m.TenantMembership(
                tenant_id=tenant, principal_id=actor, created_by=actor, updated_by=actor
            )
        )
        session.add(
            m.AccessRole(
                id=role,
                tenant_id=tenant,
                business_key="explicit-fixture",
                name="fixture",
                created_by=actor,
                updated_by=actor,
            )
        )
        session.flush()
        session.add(
            m.ServiceIdentity(
                tenant_id=tenant,
                principal_id=actor,
                business_key="fixture",
                credential_ref="fixture:unused",
                purpose="software test",
                created_by=actor,
                updated_by=actor,
            )
        )
        session.add(
            m.RoleAssignment(
                tenant_id=tenant,
                principal_id=actor,
                role_id=role,
                scope_type="tenant",
                created_by=actor,
                updated_by=actor,
            )
        )
        session.commit()

    def policy(
        *,
        effect: str = "allow",
        actions: tuple[str, ...] = ACTIONS,
        identity: UUID | None = None,
        version: int = 1,
    ) -> AssetVersionContract:
        identity = identity or uuid4()
        checksum = policy_checksum(effect=effect, actions=actions, conditions={})
        with Session(engine) as session:
            parent = session.get(m.PermissionPolicy, identity)
            if parent is None:
                parent = m.PermissionPolicy(
                    id=identity,
                    tenant_id=tenant,
                    business_key=str(identity),
                    created_by=actor,
                    updated_by=actor,
                )
                session.add(parent)
                session.flush()
            session.add(
                m.PermissionPolicyVersion(
                    tenant_id=tenant,
                    policy_id=identity,
                    version=version,
                    effect=effect,
                    actions=list(actions),
                    conditions={},
                    schema_version=1,
                    checksum=checksum,
                    created_by=actor,
                )
            )
            session.flush()
            parent.current_version = version
            session.commit()
        return AssetVersionContract(
            kind="permission_policy",
            object_id=identity,
            version=version,
            checksum=checksum,
            scope=AssetScopeContract(tenant_id=tenant),
        )

    iam, first, second = policy(), policy(), policy()
    with Session(engine) as session:
        session.add(
            m.RolePolicyBinding(
                tenant_id=tenant,
                role_id=role,
                policy_id=iam.object_id,
                policy_version=1,
                created_by=actor,
            )
        )
        session.commit()
    iam_queries: list[Any] = []

    def sessions() -> SqlPort:
        return SqlPort(engine, iam_queries)

    audit = SimpleNamespace(record_denial=AsyncMock())
    authorization = AuthorizationService(
        SqlAuthorizationReader(cast(async_sessionmaker[AsyncSession], sessions)),
        cast(SecurityAuditWriter, audit),
    )
    subject = AuthorizationSubject(
        actor,
        ActorType.SERVICE,
        AuthenticationMethod.TRUSTED_SYSTEM,
        tenant,
        "fixture",
        "fixture",
        "1" * 32,
    )
    targets = tuple(
        (AuthorizationRequest(action, kind, uuid4(), ResourceScope(tenant)), ResourceAttributes())
        for action, kind in (("workspace:read", "workspace"), ("connector:read", "connector"))
    )
    port = SqlPort(engine, [])
    try:
        yield SimpleNamespace(
            engine=engine,
            actor=actor,
            tenant=tenant,
            role=role,
            policy=policy,
            iam=iam,
            first=first,
            second=second,
            groups=((first,), (second,)),
            targets=targets,
            iam_queries=iam_queries,
            port=port,
            authorization=authorization,
            subject=subject,
            audit=audit,
        )
    finally:
        port.session.close()
        engine.dispose()


async def run(case: SimpleNamespace) -> Any:
    return await require_selected_permission_sets(
        cast(AsyncSession, case.port), case.authorization, case.subject, case.groups, case.targets
    )


def snapshots(case: SimpleNamespace) -> int:
    return sum(q.column_descriptions[0]["entity"] is m.TenantMembership for q in case.iam_queries)


@pytest.mark.parametrize("count", [1, 3, 9])
async def test_actual_sql_batch_replaces_n_times_iam_with_two_fresh_snapshots(
    case: SimpleNamespace, count: int
) -> None:
    case.targets = tuple(case.targets[i % 2] for i in range(count))
    for target, attrs in case.targets:
        for group in case.groups:
            await require_selected_permissions(
                cast(AsyncSession, case.port),
                case.authorization,
                case.subject,
                group,
                target,
                attrs,
            )
    assert snapshots(case) == count * 6
    assert len(case.port.queries) == count * 2
    case.iam_queries.clear()
    case.port.queries.clear()
    await run(case)
    assert snapshots(case) == 2 and len(case.iam_queries) == 10
    assert len(case.port.queries) == 2
    for statement, ref in zip(case.port.queries, (case.first, case.second), strict=True):
        assert statement.compile().params == {
            "tenant_id_1": case.tenant,
            "policy_id_1": ref.object_id,
            "version_1": 1,
            "schema_version_1": 1,
        }


async def test_duplicate_versions_read_once_but_groups_and_all_origins_are_preserved(
    case: SimpleNamespace,
) -> None:
    case.groups = ((case.first,), (case.second, case.first))
    with capture_authorizations() as capture:
        context = await run(case)
    envelope = capture.envelope()
    assert len(case.port.queries) == 2 and snapshots(case) == 2
    keys = {(t.action, t.resource_type, t.resource_id) for t, _ in case.targets}
    keys |= {
        ("policy:read", "permission_policy", ref.object_id) for ref in (case.first, case.second)
    }
    for action, kind, identity in keys:
        checks = [
            c
            for c in envelope.checks
            if (c.action, c.resource_type, c.resource_id) == (action, kind, identity)
        ]
        assert len([c for c in checks if c.origin == "iam"]) == 2
        assert len([c for c in checks if c.origin == "final_action"]) == 2
        assert all(c.allowed for c in checks)
    common = {c.snapshot_checksum for c in envelope.checks if c.origin == "final_action"}
    assert len(common) == 1
    selected = [c for c in envelope.checks if c.origin == "selected_policy"]
    assert len(selected) == len(case.targets) * 2
    for check in selected:
        stored = envelope.snapshots[check.snapshot_checksum]
        assert stored.actor.membership_id == context.membership_id
        assert {g.policy_id for g in stored.grants} in (
            {case.first.object_id},
            {case.first.object_id, case.second.object_id},
        )


@pytest.mark.parametrize("group", [0, 1])
@pytest.mark.parametrize("effect", ["allow", "deny"])
async def test_each_group_must_allow_every_target_without_union(
    case: SimpleNamespace, group: int, effect: str
) -> None:
    ref = case.policy(effect=effect, actions=("workspace:read",))
    groups = list(case.groups)
    groups[group] = (ref,)
    case.groups = tuple(groups)
    with capture_authorizations() as capture, pytest.raises(AuthorizationDenied):
        await run(case)
    assert any(c.origin == "selected_policy" and not c.allowed for c in capture.checks)


@pytest.mark.parametrize("change", ["binding", "principal", "actor_type", "role"])
async def test_real_iam_revocation_during_policy_io_rejects_the_whole_batch(
    case: SimpleNamespace, change: str
) -> None:
    def revoke() -> None:
        with Session(case.engine) as session:
            if change == "binding":
                session.execute(delete(m.RolePolicyBinding))
            elif change == "role":
                session.execute(update(m.AccessRole).values(status="disabled"))
            else:
                values = (
                    {"actor_type": "human"} if change == "actor_type" else {"status": "disabled"}
                )
                session.execute(update(m.Principal).values(**values))
            session.commit()

    case.port.after_read = revoke
    with capture_authorizations() as capture, pytest.raises(AuthorizationDenied):
        await run(case)
    assert snapshots(case) == 2
    assert not any(c.origin == "selected_policy" for c in capture.checks)
    case.audit.record_denial.assert_awaited()


@pytest.mark.parametrize(
    "change",
    ["tenant", "organization", "workspace", "kind", "id", "version", "schema", "checksum", "body"],
)
async def test_wrong_exact_policy_reference_or_body_is_never_admitted(
    case: SimpleNamespace, change: str
) -> None:
    ref = case.first
    if change in {"tenant", "organization", "workspace"}:
        key = "tenant_id" if change == "tenant" else change + "_id"
        ref = ref.model_copy(update={"scope": ref.scope.model_copy(update={key: uuid4()})})
    elif change == "body":
        with Session(case.engine) as session:
            session.execute(
                update(m.PermissionPolicyVersion)
                .where(m.PermissionPolicyVersion.policy_id == ref.object_id)
                .values(actions=["workspace:read"])
            )
            session.commit()
    else:
        key = {"id": "object_id", "schema": "schema_version"}.get(change, change)
        value = (
            uuid4()
            if change == "id"
            else "tool"
            if change == "kind"
            else "0" * 64
            if change == "checksum"
            else 999
        )
        ref = ref.model_copy(update={key: value})
    case.groups = ((ref,), (case.second,))
    with pytest.raises(InvalidMutation):
        await run(case)


async def test_fixed_older_versions_remain_valid_and_nothing_is_cached_across_calls(
    case: SimpleNamespace,
) -> None:
    case.policy(identity=case.first.object_id, version=2, effect="deny")
    await run(case)
    await run(case)
    assert len(case.port.queries) == 4 and snapshots(case) == 4
    assert all(q.compile().params["version_1"] == 1 for q in case.port.queries)


async def test_cancelled_policy_read_propagates_without_selected_authorization(
    case: SimpleNamespace,
) -> None:
    def cancel() -> None:
        raise asyncio.CancelledError

    case.port.after_read = cancel
    with capture_authorizations() as capture, pytest.raises(asyncio.CancelledError):
        await run(case)
    assert snapshots(case) == 1
    assert not any(c.origin == "selected_policy" for c in capture.checks)


async def test_post_read_selected_checks_use_the_fresh_actual_membership(
    case: SimpleNamespace,
) -> None:
    membership = uuid4()

    def change() -> None:
        with Session(case.engine) as session:
            session.execute(update(m.TenantMembership).values(id=membership))
            session.commit()

    case.port.after_read = change
    with capture_authorizations() as capture:
        context = await run(case)
    assert context.membership_id == membership
    for check in capture.checks:
        if check.origin == "selected_policy":
            assert capture.snapshots[check.snapshot_checksum].actor.membership_id == membership


@pytest.mark.parametrize("action", ["connector:read", "policy:read"])
async def test_final_iam_must_still_allow_each_actual_target_and_policy_read(
    case: SimpleNamespace, action: str
) -> None:
    def change() -> None:
        ref = case.policy(actions=tuple(a for a in ACTIONS if a != action))
        with Session(case.engine) as session:
            session.execute(delete(m.RolePolicyBinding))
            session.add(
                m.RolePolicyBinding(
                    tenant_id=case.tenant,
                    role_id=case.role,
                    policy_id=ref.object_id,
                    policy_version=1,
                    created_by=case.actor,
                )
            )
            session.commit()

    case.port.after_read = change
    with capture_authorizations() as capture, pytest.raises(AuthorizationDenied):
        await run(case)
    assert snapshots(case) == 2
    assert any(c.origin == "iam" and c.action == action and not c.allowed for c in capture.checks)
    assert not any(c.origin == "selected_policy" for c in capture.checks)


async def test_old_final_action_call_keeps_its_default_capture_behavior(
    case: SimpleNamespace,
) -> None:
    with capture_authorizations() as capture:
        await require_current_actions(case.authorization, case.subject, case.targets)
    assert snapshots(case) == 1
    assert len([c for c in capture.checks if c.origin == "iam"]) == 1
    assert len([c for c in capture.checks if c.origin == "final_action"]) == len(case.targets)


async def test_equal_policy_groups_still_produce_two_distinct_check_indices(
    case: SimpleNamespace,
) -> None:
    case.groups = ((case.first,), (case.first,))
    with capture_authorizations() as capture:
        await run(case)
    envelope = capture.envelope()
    assert len(case.port.queries) == 1
    for target, _ in case.targets:
        indices = {
            index
            for index, check in enumerate(envelope.checks)
            if check.origin == "selected_policy"
            and check.action == target.action
            and check.resource_id == target.resource_id
        }
        assert len(indices) == 2
        assert len({envelope.checks[index].snapshot_checksum for index in indices}) == 1


@pytest.mark.parametrize("field", ["checksum", "schema_version", "scope"])
async def test_conflicting_exact_pins_never_reuse_a_version_by_identity_alone(
    case: SimpleNamespace, field: str
) -> None:
    value = (
        "0" * 64
        if field == "checksum"
        else 2
        if field == "schema_version"
        else AssetScopeContract(tenant_id=uuid4())
    )
    conflicting = case.first.model_copy(update={field: value})
    case.groups = ((case.first,), (conflicting,))
    with pytest.raises(InvalidMutation):
        await run(case)


async def test_selected_checks_never_suspend_after_the_final_fresh_snapshot(
    case: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    yielded: list[bool] = []
    original = record_authorization

    def record(*args: Any, **kwargs: Any) -> None:
        if kwargs.get("origin") == "selected_policy":
            assert snapshots(case) == 2 and not yielded
            asyncio.get_running_loop().call_soon(yielded.append, True)
        original(*args, **kwargs)

    monkeypatch.setattr(selected_permissions, "record_authorization", record)
    with capture_authorizations() as capture:
        await run(case)
    assert not yielded
    assert len([c for c in capture.checks if c.origin == "selected_policy"]) == 4
    await asyncio.sleep(0)
    assert yielded
