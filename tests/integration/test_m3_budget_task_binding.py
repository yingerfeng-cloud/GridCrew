"""Pending actual SQL accounting constraints; no model/evaluation/subject authority proof.

Docker verification is deferred by the user. These cases have not run in this batch.
"""

import asyncio
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from gridcrew_application import ActorContext, AuthenticationMethod
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain import ActorType
from gridcrew_persistence.model_budget import BudgetGrant, SqlModelBudgetLedger
from gridcrew_persistence.model_budget_accounts import (
    PROFILE,
    SqlBoundModelBudgetAccounts,
    current_daily_bucket,
)
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.models import ActivityOperation, Task
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.integration.test_m3_model_budget import (
    Admission,
)
from tests.integration.test_m3_model_budget import (
    isolated_budget_database as isolated_budget_database,
)
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context

pytestmark = pytest.mark.integration


async def test_task_round_binding_uses_real_fk_and_cannot_be_reassigned_or_deleted(
    context: Context,
) -> None:
    ctx = context
    tenant, task_id = ctx.ids["tenant"], uuid4()
    sessions = async_sessionmaker(ctx.engine, expire_on_commit=False)
    async with sessions() as session, session.begin():
        session.add(
            ModelBudgetPool(
                profile_key="m3-acceptance-v1", tenant_id=tenant, created_by=ctx.ids["owner"]
            )
        )
        session.add(
            Task(
                id=task_id,
                tenant_id=tenant,
                organization_id=ctx.ids["organization"],
                workspace_id=ctx.ids["workspace"],
                requester_principal_id=ctx.ids["owner"],
                owner_principal_id=ctx.ids["owner"],
                employee_release_id=ctx.ids["release"],
                business_key="binding-" + task_id.hex,
                goal="Unexecuted SQL bookkeeping fixture",
                risk_level="low",
                input_manifest={},
                input_digest="a" * 64,
            )
        )
        await session.flush()
        round_id, wrong_kind = uuid4(), uuid4()
        session.add_all(
            [
                ModelBudgetAccount(
                    id=round_id,
                    tenant_id=tenant,
                    profile_key="m3-acceptance-v1",
                    kind="round",
                    bucket_key="existing-sql-round",
                    limit_amount=Decimal("30"),
                    held_amount=Decimal("0"),
                    settled_amount=Decimal("0"),
                ),
                ModelBudgetAccount(
                    id=wrong_kind,
                    tenant_id=tenant,
                    profile_key="m3-acceptance-v1",
                    kind="task",
                    bucket_key=f"task:{task_id}",
                    limit_amount=Decimal("1"),
                    held_amount=Decimal("0"),
                    settled_amount=Decimal("0"),
                ),
            ]
        )
        await session.flush()
        for round_account, creator in [
            (wrong_kind, ctx.ids["owner"]),
            (round_id, ctx.other["owner"]),
            (uuid4(), ctx.ids["owner"]),
        ]:
            with pytest.raises(DBAPIError):
                async with session.begin_nested():
                    session.add(
                        ModelBudgetTaskBinding(
                            tenant_id=tenant,
                            task_id=task_id,
                            profile_key="m3-acceptance-v1",
                            round_account_id=round_account,
                            created_by=creator,
                        )
                    )
                    await session.flush()
        session.add(
            ModelBudgetTaskBinding(
                tenant_id=tenant,
                task_id=task_id,
                profile_key="m3-acceptance-v1",
                round_account_id=round_id,
                created_by=ctx.ids["owner"],
            )
        )
        await session.flush()
        for statement in [
            "UPDATE model_budget_task_bindings SET round_account_id=:round WHERE task_id=:task",
            "DELETE FROM model_budget_task_bindings WHERE task_id=:task",
        ]:
            with pytest.raises(DBAPIError, match="immutable"):
                async with session.begin_nested():
                    await session.execute(text(statement), {"round": wrong_kind, "task": task_id})
    async with sessions() as session:
        row = await session.get(ModelBudgetTaskBinding, (tenant, task_id))
        assert row is not None and row.round_account_id == round_id
    # The seeded M2 release is only a structural SQL parent; it is not model execution eligible.


async def allocation_fixture(
    ctx: Context, *, shared: bool
) -> tuple[async_sessionmaker[AsyncSession], list[Task], list[ActivityOperation]]:
    """Real allocation parents, with a synthetic ledger admission and no model sender."""
    sessions = async_sessionmaker(ctx.engine, expire_on_commit=False)
    tasks, operations = [], []
    round_id = uuid4()
    async with sessions() as session, session.begin():
        session.add(
            ModelBudgetPool(
                profile_key=PROFILE, tenant_id=ctx.ids["tenant"], created_by=ctx.ids["owner"]
            )
        )
        await session.flush()
        session.add(
            ModelBudgetAccount(
                id=round_id,
                tenant_id=ctx.ids["tenant"],
                profile_key=PROFILE,
                kind="round",
                bucket_key="allocation-concurrency-round",
                limit_amount=Decimal("30"),
            )
        )
        if shared:
            for kind, bucket, limit in (
                ("total", "total", "500"),
                ("daily", await current_daily_bucket(session), "100"),
            ):
                session.add(
                    ModelBudgetAccount(
                        tenant_id=ctx.ids["tenant"],
                        profile_key=PROFILE,
                        kind=kind,
                        bucket_key=bucket,
                        limit_amount=Decimal(limit),
                    )
                )
        await session.flush()
        for _ in range(2):
            task = Task(
                id=uuid4(),
                tenant_id=ctx.ids["tenant"],
                organization_id=ctx.ids["organization"],
                workspace_id=ctx.ids["workspace"],
                requester_principal_id=ctx.ids["owner"],
                owner_principal_id=ctx.ids["owner"],
                employee_release_id=ctx.ids["release"],
                business_key="allocation-" + uuid4().hex,
                goal="Allocation concurrency fixture, never executed",
                risk_level="low",
                input_manifest={},
                input_digest="a" * 64,
            )
            session.add(task)
            await session.flush()
            session.add(
                ModelBudgetTaskBinding(
                    tenant_id=task.tenant_id,
                    task_id=task.id,
                    profile_key=PROFILE,
                    round_account_id=round_id,
                    created_by=ctx.ids["owner"],
                )
            )
            operation = ActivityOperation(
                tenant_id=task.tenant_id,
                operation_id=uuid4(),
                task_id=task.id,
                operation_type="model_call",
                target_type="employee_release",
                target_id=ctx.ids["release"],
                request_hash="a" * 64,
                state="claimed",
                first_run_id="unexecuted-allocation-fixture",
                attempt_count=0,
            )
            session.add(operation)
            tasks.append(task)
            operations.append(operation)
    return sessions, tasks, operations


async def test_slow_input_preparation_does_not_lock_other_task_or_ledger(context: Context) -> None:
    sessions, tasks, operations = await allocation_fixture(context, shared=True)
    allocator, policy = (
        SqlBoundModelBudgetAccounts(),
        ModelPolicyDefinition(name="SQL allocation fixture"),
    )
    actor = ActorContext(
        context.ids["owner"],
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        context.ids["tenant"],
        uuid4(),
        correlation_id="allocation-test",
        trace_id="a" * 32,
    )

    def ledger(ids: tuple[UUID, ...]) -> SqlModelBudgetLedger:
        return SqlModelBudgetLedger(
            sessions,
            Admission(
                BudgetGrant(
                    actor,
                    ids,
                    context.ids["organization"],
                    context.ids["workspace"],
                    ("synthetic-allocation-policy:1",),
                )
            ),
        )

    async with sessions() as slow, slow.begin():
        first = await allocator.bound_accounts(slow, operations[0], tasks[0], policy)
        # Keep the first preparation transaction open, as slow input I/O would.
        # The second Task must both allocate AND reserve before that transaction ends.
        async with sessions() as fast, fast.begin():
            await fast.execute(text("SET LOCAL lock_timeout = '1500ms'"))
            second = await allocator.bound_accounts(fast, operations[1], tasks[1], policy)
            assert len(set(first) & set(second)) == 3
            await ledger(second).reserve_in_session(
                fast, tasks[1].tenant_id, operations[1].operation_id, "a" * 64, Decimal("0.4")
            )
    await ledger(first).reserve(
        tasks[0].tenant_id, operations[0].operation_id, "a" * 64, Decimal("0.4")
    )
    async with sessions() as session:
        accounts = tuple((await session.scalars(select(ModelBudgetAccount))).all())
        assert len(accounts) == 5
        assert all(
            a.held_amount == Decimal("0.4" if a.kind == "task" else "0.8") and a.settled_amount == 0
            for a in accounts
        )


async def test_legacy_shared_root_lock_reproduces_cross_task_allocation_timeout(
    context: Context,
) -> None:
    sessions, tasks, operations = await allocation_fixture(context, shared=True)
    allocator, policy = (
        SqlBoundModelBudgetAccounts(),
        ModelPolicyDefinition(name="SQL allocation fixture"),
    )
    async with sessions() as slow, slow.begin():
        # Reproduce the old allocation's lock while it waits for unrelated input I/O.
        await slow.scalar(select(ModelBudgetPool).with_for_update())
        await allocator.bound_accounts(slow, operations[0], tasks[0], policy)
        with pytest.raises(DBAPIError) as blocked:
            async with sessions() as fast, fast.begin():
                await fast.execute(text("SET LOCAL lock_timeout = '250ms'"))
                await allocator.bound_accounts(fast, operations[1], tasks[1], policy)
        assert getattr(blocked.value.orig, "sqlstate", None) == "55P03"
    async with sessions() as fast, fast.begin():
        # Once that old shared lock ends, the same allocation succeeds without a retry/send.
        ids = await allocator.bound_accounts(fast, operations[1], tasks[1], policy)
        assert len(set(ids)) == 4


@pytest.mark.parametrize("same_task", [False, True])
async def test_concurrent_bucket_creation_reuses_one_bounded_account_per_bucket(
    context: Context, same_task: bool
) -> None:
    sessions, tasks, operations = await allocation_fixture(context, shared=False)
    allocator, policy = (
        SqlBoundModelBudgetAccounts(),
        ModelPolicyDefinition(name="SQL allocation fixture"),
    )

    async def allocate(index: int) -> tuple[UUID, ...]:
        index = 0 if same_task else index % 2
        async with sessions() as session, session.begin():
            await session.execute(text("SET LOCAL lock_timeout = '3s'"))
            return await allocator.bound_accounts(session, operations[index], tasks[index], policy)

    results = await asyncio.gather(*(allocate(i) for i in range(8)))
    assert len({tuple(ids) for ids in results}) == (1 if same_task else 2)
    assert all(len(set(ids)) == 4 for ids in results)
    if not same_task:
        assert len(set(results[0]) & set(results[1])) == 3
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ModelBudgetAccount)) == (
            4 if same_task else 5
        )
        accounts = tuple((await session.scalars(select(ModelBudgetAccount))).all())
        caps = {
            "total": Decimal("500"),
            "daily": Decimal("100"),
            "round": Decimal("30"),
            "task": Decimal("1"),
        }
        assert all(
            a.limit_amount == caps[a.kind] and a.held_amount == a.settled_amount == 0
            for a in accounts
        )
