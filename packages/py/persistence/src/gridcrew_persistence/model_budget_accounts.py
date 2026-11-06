"""Allocate shared accounts only for an existing server-assigned Task/round binding.

This adapter cannot enroll a pool, mint a round, bind a Task, or authorize supplier I/O.
The assignment writer must later prove the actual EvaluationRun/round and authorization.
"""

from datetime import date, datetime
from decimal import Decimal, localcontext
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from gridcrew_application import IdempotencyConflict, InvalidMutation, ResourceNotFound
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain.model_budget import CEILINGS, money
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetReservation,
    ModelBudgetReservationAccount,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.models import ActivityOperation, Task

PROFILE = "m3-acceptance-v1"
CALENDAR = ZoneInfo("Asia/Shanghai")


def policy_caps(policy: ModelPolicyDefinition) -> dict[str, Decimal]:
    with localcontext() as precision:
        precision.prec = 50
        caps = {
            kind: money(Decimal(getattr(policy.budgets, kind)) / Decimal(policy.budgets.scale))
            for kind in CEILINGS
        }
    if any(value <= 0 or value > CEILINGS[kind] for kind, value in caps.items()):
        raise InvalidMutation("Model policy requires positive approved CNY limits")
    return caps


async def current_daily_bucket(session: AsyncSession) -> str:
    value = await session.scalar(text("SELECT clock_timestamp()"))
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise InvalidMutation("Budget calendar requires an aware database time")
    return f"daily:{value.astimezone(CALENDAR).date().isoformat()}"


async def verify_sending_day(
    session: AsyncSession, tenant: UUID, account_ids: tuple[UUID, ...]
) -> None:
    daily = await session.scalar(
        select(ModelBudgetAccount).where(
            ModelBudgetAccount.tenant_id == tenant,
            ModelBudgetAccount.id.in_(account_ids),
            ModelBudgetAccount.profile_key == PROFILE,
            ModelBudgetAccount.kind == "daily",
        )
    )
    if (
        daily is None
        or daily.tenant_id != tenant
        or daily.id not in account_ids
        or daily.profile_key != PROFILE
        or daily.kind != "daily"
        or daily.bucket_key != await current_daily_bucket(session)
    ):
        raise InvalidMutation("Unsent request belongs to a different budget calendar day")


class SqlBoundModelBudgetAccounts:
    async def bound_accounts(
        self,
        session: AsyncSession,
        operation: ActivityOperation,
        task: Task,
        policy: ModelPolicyDefinition,
    ) -> tuple[UUID, ...]:
        if operation.tenant_id != task.tenant_id or operation.task_id != task.id:
            raise InvalidMutation("Budget allocation differs from its concrete Task")
        caps = policy_caps(policy)
        reservation = await session.scalar(
            select(ModelBudgetReservation).where(
                ModelBudgetReservation.tenant_id == task.tenant_id,
                ModelBudgetReservation.operation_id == operation.operation_id,
            )
        )
        # Allocating a bucket does not change a balance. Do not hold the shared
        # funding lock across the caller's subsequent input and dependency I/O.
        # The unique bucket key arbitrates concurrent allocation; reserve/settle
        # still serialize and check all balances in the original ledger.
        pool = await session.scalar(
            select(ModelBudgetPool).where(ModelBudgetPool.profile_key == PROFILE)
        )
        if pool is None or pool.tenant_id != task.tenant_id or pool.profile_key != PROFILE:
            raise ResourceNotFound("Approved tenant funding pool is unavailable")
        binding = await session.get(ModelBudgetTaskBinding, (task.tenant_id, task.id))
        if (
            binding is None
            or binding.tenant_id != task.tenant_id
            or binding.task_id != task.id
            or binding.profile_key != PROFILE
        ):
            raise ResourceNotFound("Task has no authoritative budget round assignment")
        round_account = await session.scalar(
            select(ModelBudgetAccount).where(
                ModelBudgetAccount.tenant_id == task.tenant_id,
                ModelBudgetAccount.id == binding.round_account_id,
                ModelBudgetAccount.profile_key == PROFILE,
                ModelBudgetAccount.kind == "round",
            )
        )
        if (
            round_account is None
            or round_account.id != binding.round_account_id
            or round_account.tenant_id != task.tenant_id
            or round_account.profile_key != PROFILE
            or round_account.kind != "round"
            or round_account.limit_amount > caps["round"]
        ):
            raise InvalidMutation(
                "Assigned round budget is unavailable or exceeds the fixed policy"
            )
        if reservation is not None:
            if (
                reservation.tenant_id != task.tenant_id
                or reservation.operation_id != operation.operation_id
                or reservation.request_hash != operation.request_hash
            ):
                raise IdempotencyConflict("Original budget request hash changed")
            linked_accounts = tuple(
                (
                    await session.scalars(
                        select(ModelBudgetAccount)
                        .join(
                            ModelBudgetReservationAccount,
                            (
                                ModelBudgetReservationAccount.tenant_id
                                == ModelBudgetAccount.tenant_id
                            )
                            & (ModelBudgetReservationAccount.account_id == ModelBudgetAccount.id),
                        )
                        .where(
                            ModelBudgetReservationAccount.tenant_id == task.tenant_id,
                            ModelBudgetReservationAccount.reservation_id == reservation.id,
                        )
                        .order_by(ModelBudgetAccount.kind)
                    )
                ).all()
            )
            self._validate(linked_accounts, task, round_account.id, caps)
            return tuple(a.id for a in linked_accounts)
        buckets = {
            "total": "total",
            "daily": await current_daily_bucket(session),
            "task": f"task:{task.id}",
        }
        accounts = [round_account]
        for kind, bucket in buckets.items():
            account = await session.scalar(
                select(ModelBudgetAccount).where(
                    ModelBudgetAccount.tenant_id == task.tenant_id,
                    ModelBudgetAccount.profile_key == PROFILE,
                    ModelBudgetAccount.kind == kind,
                    ModelBudgetAccount.bucket_key == bucket,
                )
            )
            if account is None:
                await session.execute(
                    insert(ModelBudgetAccount)
                    .values(
                        id=uuid4(),
                        tenant_id=task.tenant_id,
                        profile_key=PROFILE,
                        kind=kind,
                        bucket_key=bucket,
                        limit_amount=caps[kind],
                        held_amount=Decimal("0"),
                        settled_amount=Decimal("0"),
                    )
                    .on_conflict_do_nothing(constraint="uq_model_budget_bucket")
                )
                account = await session.scalar(
                    select(ModelBudgetAccount).where(
                        ModelBudgetAccount.tenant_id == task.tenant_id,
                        ModelBudgetAccount.profile_key == PROFILE,
                        ModelBudgetAccount.kind == kind,
                        ModelBudgetAccount.bucket_key == bucket,
                    )
                )
                if account is None:
                    raise InvalidMutation("Concurrent budget allocation belongs to another tenant")
            if account.kind != kind or account.bucket_key != bucket:
                raise InvalidMutation("Budget account does not match the server-selected bucket")
            accounts.append(account)
        self._validate(tuple(accounts), task, round_account.id, caps)
        await session.flush()
        return tuple(a.id for a in sorted(accounts, key=lambda a: a.kind))

    @staticmethod
    def _validate(
        accounts: tuple[ModelBudgetAccount, ...],
        task: Task,
        round_id: UUID,
        caps: dict[str, Decimal],
    ) -> None:
        by_kind = {a.kind: a for a in accounts}
        if (
            len(accounts) != 4
            or len({a.id for a in accounts}) != 4
            or set(by_kind) != set(caps)
            or any(
                a.tenant_id != task.tenant_id
                or a.profile_key != PROFILE
                or money(a.limit_amount) <= 0
                or a.limit_amount > caps[a.kind]
                for a in accounts
            )
        ):
            raise InvalidMutation("Allocated budget graph differs from its approved scope or caps")
        if (
            by_kind["total"].bucket_key != "total"
            or by_kind["task"].bucket_key != f"task:{task.id}"
            or by_kind["round"].id != round_id
        ):
            raise InvalidMutation("Allocated budget graph belongs to a different Task or round")
        try:
            day = date.fromisoformat(by_kind["daily"].bucket_key.removeprefix("daily:"))
        except ValueError:
            raise InvalidMutation(
                "Original daily account has no canonical calendar binding"
            ) from None
        if by_kind["daily"].bucket_key != f"daily:{day.isoformat()}":
            raise InvalidMutation("Original daily account has no canonical calendar binding")
