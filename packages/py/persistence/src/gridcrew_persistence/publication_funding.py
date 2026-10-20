"""Read-only repeatable snapshots of the one shared funding root and actual ledger sums."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_application.publication_funding import (
    FundingAccountFacts,
    FundingLedgerFacts,
    PublicationFundingUnavailable,
)
from gridcrew_contracts.model_budget_enrollment import FUNDING_PROFILE
from sqlalchemy import and_, distinct, func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetReservation,
    ModelBudgetReservationAccount,
    ModelBudgetSettlement,
)
from gridcrew_persistence.models import ActivityOperation, Task


def integer(value: object) -> int:
    if type(value) is not int or value < 0:
        raise InvalidMutation("Shared funding aggregate has a noninteger count")
    return value


def amount(value: object) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise InvalidMutation("Shared funding aggregate has no exact monetary source")
    return value


class SqlPublicationFundingReader:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> "SqlPublicationFundingReader":
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def read(self, tenant: UUID) -> FundingLedgerFacts | None:
        try:
            async with self.sessions() as session, session.begin():
                # First SQL statement: all totals and graph counts share one committed snapshot.
                # This cannot lock funds, mutate facts, allocate accounts or settle a call.
                await session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                pool = await session.scalar(
                    select(ModelBudgetPool).where(ModelBudgetPool.profile_key == FUNDING_PROFILE)
                )
                if pool is None or pool.tenant_id != tenant:
                    return None
                if pool.profile_key != FUNDING_PROFILE:
                    raise InvalidMutation("Funding root differs from the approved profile")
                observed_at = await session.scalar(select(func.transaction_timestamp()))
                if not isinstance(observed_at, datetime) or observed_at.tzinfo is None:
                    raise InvalidMutation("Funding snapshot requires aware database time")

                account = aliased(ModelBudgetAccount)
                links = aliased(ModelBudgetReservationAccount)
                reservation = aliased(ModelBudgetReservation)
                settlement = aliased(ModelBudgetSettlement)
                held = (
                    select(func.coalesce(func.sum(reservation.amount), Decimal("0")))
                    .select_from(links)
                    .join(
                        reservation,
                        and_(
                            reservation.tenant_id == links.tenant_id,
                            reservation.id == links.reservation_id,
                        ),
                    )
                    .where(
                        links.tenant_id == account.tenant_id,
                        links.account_id == account.id,
                        reservation.state.in_(("held", "pending")),
                    )
                    .correlate(account)
                    .scalar_subquery()
                )
                paid = (
                    select(func.coalesce(func.sum(settlement.amount), Decimal("0")))
                    .select_from(links)
                    .join(
                        settlement,
                        and_(
                            settlement.tenant_id == links.tenant_id,
                            settlement.reservation_id == links.reservation_id,
                        ),
                    )
                    .where(
                        links.tenant_id == account.tenant_id,
                        links.account_id == account.id,
                        settlement.kind.in_(("primary", "additional")),
                    )
                    .correlate(account)
                    .scalar_subquery()
                )
                linked = (
                    select(func.count())
                    .select_from(links)
                    .where(links.tenant_id == account.tenant_id, links.account_id == account.id)
                    .correlate(account)
                    .scalar_subquery()
                )
                rows = (
                    await session.execute(
                        select(
                            account,
                            held.label("recomputed_held"),
                            paid.label("recomputed_settled"),
                            linked.label("linked_reservations"),
                        )
                        .where(
                            account.tenant_id == tenant,
                            account.profile_key == FUNDING_PROFILE,
                            account.kind.in_(("total", "daily")),
                        )
                        .order_by(account.id)
                        .limit(4097)
                    )
                ).all()
                if len(rows) > 4096:
                    raise PublicationFundingUnavailable(
                        "Shared funding account read exceeds its bound"
                    )
                accounts = []
                for row in rows:
                    a = row[0]
                    if a.tenant_id != tenant or a.profile_key != FUNDING_PROFILE:
                        raise InvalidMutation("Funding account belongs to a different root")
                    accounts.append(
                        FundingAccountFacts(
                            a.id,
                            a.kind,
                            a.bucket_key,
                            amount(a.limit_amount),
                            amount(a.held_amount),
                            amount(a.settled_amount),
                            amount(row[1]),
                            amount(row[2]),
                            integer(row[3]),
                        )
                    )
                r = aliased(ModelBudgetReservation)
                association = aliased(ModelBudgetReservationAccount)
                a = aliased(ModelBudgetAccount)
                s = aliased(ModelBudgetSettlement)
                link_count = (
                    select(func.count())
                    .select_from(association)
                    .where(association.tenant_id == r.tenant_id, association.reservation_id == r.id)
                    .correlate(r)
                    .scalar_subquery()
                )
                dimensions = (
                    select(func.count(distinct(a.kind)))
                    .select_from(association)
                    .join(
                        a,
                        and_(a.tenant_id == association.tenant_id, a.id == association.account_id),
                    )
                    .where(
                        association.tenant_id == r.tenant_id,
                        association.reservation_id == r.id,
                        a.profile_key == FUNDING_PROFILE,
                        a.kind.in_(("total", "daily", "round", "task")),
                    )
                )
                dimension_count = dimensions.correlate(r).scalar_subquery()
                day_bucket = (
                    select(func.min(a.bucket_key))
                    .select_from(association)
                    .join(
                        a,
                        and_(a.tenant_id == association.tenant_id, a.id == association.account_id),
                    )
                    .where(
                        association.tenant_id == r.tenant_id,
                        association.reservation_id == r.id,
                        a.profile_key == FUNDING_PROFILE,
                        a.kind == "daily",
                    )
                    .correlate(r)
                    .scalar_subquery()
                )
                original_day = "daily:" + func.to_char(
                    func.timezone("Asia/Shanghai", r.sent_at), "YYYY-MM-DD"
                )
                all_charges = (
                    select(func.count())
                    .select_from(s)
                    .where(s.tenant_id == r.tenant_id, s.reservation_id == r.id)
                    .correlate(r)
                    .scalar_subquery()
                )
                primary = (
                    select(func.count())
                    .select_from(s)
                    .where(
                        s.tenant_id == r.tenant_id, s.reservation_id == r.id, s.kind == "primary"
                    )
                    .correlate(r)
                    .scalar_subquery()
                )
                released = (
                    select(func.count())
                    .select_from(s)
                    .where(
                        s.tenant_id == r.tenant_id,
                        s.reservation_id == r.id,
                        s.kind == "unsent_release",
                    )
                    .correlate(r)
                    .scalar_subquery()
                )
                invalid = or_(
                    link_count != 4,
                    dimension_count != 4,
                    r.state.not_in(("held", "pending", "settled", "released")),
                    r.amount <= 0,
                    r.amount > 1,
                    r.revision < 1,
                    and_(
                        r.state == "settled", or_(r.sent_at.is_(None), primary != 1, released != 0)
                    ),
                    and_(
                        r.state == "released",
                        or_(r.sent_at.is_not(None), released != 1, all_charges != 1),
                    ),
                    and_(r.state.in_(("held", "pending")), all_charges != 0),
                    and_(r.state == "pending", r.sent_at.is_(None)),
                    and_(r.sent_at.is_not(None), day_bucket != original_day),
                    ActivityOperation.operation_id.is_(None),
                    Task.id.is_(None),
                    ActivityOperation.operation_type != "model_call",
                    ActivityOperation.target_type != "employee_release",
                    ActivityOperation.request_hash != r.request_hash,
                    ActivityOperation.target_id != Task.employee_release_id,
                )
                total_count = integer(
                    await session.scalar(
                        select(func.count())
                        .select_from(ModelBudgetReservation)
                        .where(ModelBudgetReservation.tenant_id == tenant)
                    )
                )
                if total_count > 65536:
                    raise PublicationFundingUnavailable(
                        "Shared funding reservation read exceeds its bound"
                    )
                invalid_count = integer(
                    await session.scalar(
                        select(func.count())
                        .select_from(r)
                        .outerjoin(
                            ActivityOperation,
                            and_(
                                ActivityOperation.tenant_id == r.tenant_id,
                                ActivityOperation.operation_id == r.operation_id,
                            ),
                        )
                        .outerjoin(
                            Task,
                            and_(
                                Task.tenant_id == ActivityOperation.tenant_id,
                                Task.id == ActivityOperation.task_id,
                            ),
                        )
                        .where(r.tenant_id == tenant, invalid)
                    )
                )
                unresolved = integer(
                    await session.scalar(
                        select(func.count())
                        .select_from(ModelBudgetReservation)
                        .where(
                            ModelBudgetReservation.tenant_id == tenant,
                            ModelBudgetReservation.state.in_(("held", "pending")),
                        )
                    )
                )
                return FundingLedgerFacts(
                    tenant,
                    pool.created_by,
                    tuple(accounts),
                    total_count,
                    invalid_count,
                    unresolved,
                    observed_at,
                )
        except SQLAlchemyError:
            raise PublicationFundingUnavailable("Shared funding ledger is unavailable") from None
