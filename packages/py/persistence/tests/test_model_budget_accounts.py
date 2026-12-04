"""SQL allocator composition with an in-memory session double, not PostgreSQL proof."""

from datetime import UTC, datetime
from decimal import Decimal, localcontext
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import IdempotencyConflict, InvalidMutation, ResourceNotFound
from gridcrew_contracts.runtime_policies import BudgetLimits, ModelPolicyDefinition
from gridcrew_persistence.model_budget_accounts import (
    PROFILE,
    SqlBoundModelBudgetAccounts,
    current_daily_bucket,
    policy_caps,
    verify_sending_day,
)
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetReservation,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.models import ActivityOperation, Task
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.dml import Insert
from sqlalchemy.sql.elements import TextClause


class Fixture:
    def __init__(self) -> None:
        self.tenant, self.task_id = uuid4(), uuid4()
        self.task = Task(id=self.task_id, tenant_id=self.tenant)
        self.operation = ActivityOperation(
            operation_id=uuid4(), tenant_id=self.tenant, task_id=self.task_id, request_hash="a" * 64
        )
        self.pool: ModelBudgetPool | None = ModelBudgetPool(
            profile_key=PROFILE, tenant_id=self.tenant, created_by=uuid4()
        )
        self.policy = ModelPolicyDefinition(name="Software fixed policy")
        self.now = datetime(2026, 10, 13, 15, 59, 59, tzinfo=UTC)  # Shanghai 23:59:59.
        self.accounts = {
            kind: ModelBudgetAccount(
                id=uuid4(),
                tenant_id=self.tenant,
                profile_key=PROFILE,
                kind=kind,
                bucket_key={
                    "total": "total",
                    "daily": "daily:2026-10-13",
                    "task": f"task:{self.task_id}",
                    "round": "software-existing-round",
                }[kind],
                limit_amount=cap,
                held_amount=Decimal("0"),
                settled_amount=Decimal("0"),
            )
            for kind, cap in policy_caps(self.policy).items()
        }
        self.binding: ModelBudgetTaskBinding | None = ModelBudgetTaskBinding(
            tenant_id=self.tenant,
            task_id=self.task_id,
            profile_key=PROFILE,
            round_account_id=self.accounts["round"].id,
            created_by=uuid4(),
        )
        self.reservation: ModelBudgetReservation | None = None
        self.added: list[ModelBudgetAccount] = []
        self.flushes = 0
        self.clock_reads = 0
        self.queries: list[str] = []
        self.bound = SqlBoundModelBudgetAccounts()

    async def scalar(self, query: Any) -> object:
        self.queries.append(str(query))
        if isinstance(query, TextClause):
            self.clock_reads += 1
            return self.now
        model = query.column_descriptions[0]["entity"]
        if model is ModelBudgetPool:
            return self.pool
        if model is ModelBudgetReservation:
            return self.reservation
        if model is ModelBudgetAccount:
            values = query.compile().params
            return self.accounts.get(values["kind_1"])
        raise AssertionError("Unexpected software query")

    async def get(self, model: object, identity: object) -> object:
        assert model is ModelBudgetTaskBinding
        assert identity == (self.tenant, self.task_id)
        return self.binding

    async def scalars(self, _: object) -> SimpleNamespace:
        return SimpleNamespace(all=lambda: tuple(self.accounts.values()))

    def add(self, account: ModelBudgetAccount) -> None:
        self.added.append(account)
        self.accounts[account.kind] = account

    async def execute(self, query: object) -> None:
        assert isinstance(query, Insert)
        self.add(ModelBudgetAccount(**query.compile().params))

    async def flush(self) -> None:
        self.flushes += 1

    async def allocate(self) -> tuple[UUID, ...]:
        return await self.bound.bound_accounts(
            cast(AsyncSession, self), self.operation, self.task, self.policy
        )

    def reserve_fixture(self) -> None:
        self.reservation = ModelBudgetReservation(
            id=uuid4(),
            tenant_id=self.tenant,
            operation_id=self.operation.operation_id,
            request_hash=self.operation.request_hash,
            amount=Decimal("0.01"),
            state="held",
            revision=1,
        )


async def test_fresh_allocation_reuses_shared_accounts_and_derives_day_from_database() -> None:
    f = Fixture()
    ids = await f.allocate()
    assert set(ids) == {a.id for a in f.accounts.values()}
    assert not f.added and f.flushes == 1 and f.clock_reads == 1
    pool_reads = [q for q in f.queries if "model_budget_pools" in q]
    assert pool_reads and all("FOR UPDATE" not in q for q in pool_reads)


async def test_only_missing_day_and_task_accounts_are_created() -> None:
    f = Fixture()
    del f.accounts["daily"], f.accounts["task"]
    await f.allocate()
    assert {a.kind for a in f.added} == {"daily", "task"}
    assert f.accounts["daily"].bucket_key == "daily:2026-10-13"
    assert f.accounts["task"].bucket_key == f"task:{f.task_id}"
    assert all(a.held_amount == 0 and a.settled_amount == 0 for a in f.added)


async def test_reserved_operation_reuses_original_graph_after_midnight_without_new_money() -> None:
    f = Fixture()
    f.reserve_fixture()
    f.now = datetime(2026, 10, 13, 16, 0, tzinfo=UTC)
    assert set(await f.allocate()) == {a.id for a in f.accounts.values()}
    assert not f.added and f.flushes == 0 and f.clock_reads == 0
    assert not any("FOR UPDATE" in q for q in f.queries)


async def test_unsent_original_day_is_rejected_for_sending_after_midnight() -> None:
    f = Fixture()
    ids = tuple(a.id for a in f.accounts.values())
    await verify_sending_day(cast(AsyncSession, f), f.tenant, ids)
    f.now = datetime(2026, 10, 13, 16, 0, tzinfo=UTC)
    with pytest.raises(InvalidMutation, match="calendar day"):
        await verify_sending_day(cast(AsyncSession, f), f.tenant, ids)


async def test_missing_round_assignment_never_mints_a_round_or_an_account() -> None:
    f = Fixture()
    f.binding = None
    with pytest.raises(ResourceNotFound, match="round assignment"):
        await f.allocate()
    assert not f.added and f.clock_reads == 0


async def test_foreign_funding_root_cannot_mint_another_pool() -> None:
    f = Fixture()
    assert f.pool is not None
    f.pool.tenant_id = uuid4()
    with pytest.raises(ResourceNotFound, match="funding pool"):
        await f.allocate()
    assert not f.added


async def test_changed_request_hash_cannot_reassign_original_accounts() -> None:
    f = Fixture()
    f.reserve_fixture()
    assert f.reservation is not None
    f.reservation.request_hash = "b" * 64
    with pytest.raises(IdempotencyConflict):
        await f.allocate()
    assert not f.added and f.clock_reads == 0


@pytest.mark.parametrize(
    "kind,field,value",
    [
        ("task", "bucket_key", "task:another-task"),
        ("total", "bucket_key", "new-total"),
        ("daily", "bucket_key", "daily:synthetic"),
        ("round", "id", UUID(int=99)),
        ("daily", "profile_key", "another-profile"),
        ("daily", "tenant_id", UUID(int=99)),
        ("task", "limit_amount", Decimal("1.01")),
    ],
)
async def test_unrelated_or_oversized_original_account_graph_is_rejected(
    kind: str,
    field: str,
    value: object,
) -> None:
    f = Fixture()
    f.reserve_fixture()
    setattr(f.accounts[kind], field, value)
    with pytest.raises(InvalidMutation):
        await f.allocate()
    assert not f.added


async def test_lower_fixed_policy_never_resets_existing_shared_balance() -> None:
    f = Fixture()
    f.policy = ModelPolicyDefinition(
        name="Lower fixed policy", budgets=BudgetLimits(total=100000000)
    )
    with pytest.raises(InvalidMutation):
        await f.allocate()
    assert not f.added and f.accounts["total"].limit_amount == Decimal("500")


async def test_calendar_uses_aware_database_time_and_exact_policy_precision() -> None:
    f = Fixture()
    f.now = datetime(2026, 10, 13, 16, 0, tzinfo=UTC)
    assert await current_daily_bucket(cast(AsyncSession, f)) == "daily:2026-10-14"
    policy = ModelPolicyDefinition(
        name="Micro budget", budgets=BudgetLimits(daily=12345678, round=10000000)
    )
    with localcontext() as precision:
        precision.prec = 4
        assert policy_caps(policy)["daily"] == Decimal("12.345678")
    f.now = datetime(2026, 10, 13)  # Deliberate invalid database response.
    with pytest.raises(InvalidMutation, match="aware database time"):
        await current_daily_bucket(cast(AsyncSession, f))
