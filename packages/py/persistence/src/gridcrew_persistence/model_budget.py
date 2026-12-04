"""Atomic budget primitive; server admission and receipt verification are mandatory ports.

No HTTP entry point, provider I/O, automatic retry, or Task state mutation exists here.
The Model Gateway must supply concrete authority before wiring this adapter into a runtime.
"""

import hashlib
import logging
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol, cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    IdempotencyConflict,
    InvalidMutation,
    ResourceNotFound,
)
from gridcrew_application.model_budget_observation import (
    BudgetAccountKind,
    BudgetSettlementKind,
    ModelBudgetObservation,
)
from gridcrew_application.platform import MutationMetadata
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.model_calibration import CALIBRATION_OPERATION
from gridcrew_contracts.model_execution import ModelNativeSendWindow
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.model_budget import BudgetBalance, BudgetExhausted, money
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetReservation,
    ModelBudgetReservationAccount,
    ModelBudgetSettlement,
)
from gridcrew_persistence.models import ActivityOperation, Evidence, Task


@dataclass(frozen=True, slots=True)
class BudgetGrant:
    context: ActorContext
    account_ids: tuple[UUID, ...]
    organization_id: UUID | None
    workspace_id: UUID | None
    policy_versions: tuple[str, ...]
    task_model_call_limit: int | None = None
    allowed_model_targets: tuple[str, ...] = ()
    model_policy_reference: AssetVersionContract | None = None
    model_policy_definition: ModelPolicyDefinition | None = None
    verified_targets: tuple[ModelTargetDescriptor, ...] = field(default=(), repr=False)
    native_send_window: ModelNativeSendWindow | None = field(default=None, repr=False)
    # IDs come from verified server execution/round/calendar bindings, never a model or API payload.


class BudgetAdmission(Protocol):
    async def verify_operation(
        self, session: AsyncSession, operation: ActivityOperation
    ) -> BudgetGrant: ...
    async def verify_charge(
        self,
        session: AsyncSession,
        reservation: ModelBudgetReservation,
        evidence: Evidence,
        amount: Decimal,
        *,
        additional: bool,
    ) -> BudgetGrant: ...


@dataclass(frozen=True, slots=True)
class ReservationFact:
    id: UUID
    operation_id: UUID
    amount: Decimal
    state: str
    sent_at: datetime | None


class TestCostVerification(Protocol):
    async def verify(
        self, session: AsyncSession, reservation: ModelBudgetReservation
    ) -> tuple[BudgetGrant, Evidence, Decimal]: ...

    async def assert_available(self, session: AsyncSession, tenant: UUID) -> None: ...


class UnsentReleaseVerification(Protocol):
    async def verify(self, session: AsyncSession, operation: ActivityOperation) -> BudgetGrant: ...


class SqlModelBudgetLedger:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        admission: BudgetAdmission,
        *,
        observation: ModelBudgetObservation | None = None,
        test_costs: TestCostVerification | None = None,
        unsent_releases: UnsentReleaseVerification | None = None,
    ) -> None:
        self._sessions, self._admission = sessions, admission
        self._observation = observation
        self._test_costs = test_costs
        self._unsent_releases = unsent_releases

    async def _locked_operation(
        self, session: AsyncSession, tenant: UUID, operation_id: UUID, request_hash: str
    ) -> ActivityOperation:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"model-budget:{tenant}:{operation_id}"},
        )
        operation = await session.scalar(
            select(ActivityOperation)
            .where(
                ActivityOperation.tenant_id == tenant,
                ActivityOperation.operation_id == operation_id,
            )
            .with_for_update()
        )
        if operation is None:
            raise ResourceNotFound("Model operation does not exist")
        if (operation.operation_type, operation.target_type) not in {
            ("model_call", "employee_release"),
            (CALIBRATION_OPERATION, "task"),
        } or operation.request_hash != request_hash:
            raise IdempotencyConflict("Model operation identity or hash differs")
        return operation

    async def _operation(
        self, session: AsyncSession, tenant: UUID, operation_id: UUID, request_hash: str
    ) -> tuple[ActivityOperation, BudgetGrant]:
        operation = await self._locked_operation(session, tenant, operation_id, request_hash)
        grant = await self._admission.verify_operation(session, operation)
        if (
            grant.context.tenant_id != tenant
            or len(grant.account_ids) != 4
            or len(set(grant.account_ids)) != 4
        ):
            raise InvalidMutation("Budget admission has an invalid tenant or account graph")
        await _scope(session, operation, grant)
        return operation, grant

    async def _accounts(
        self, session: AsyncSession, tenant: UUID, identities: tuple[UUID, ...]
    ) -> tuple[ModelBudgetAccount, ...]:
        # Lock the shared funding root first, then every dimension in one fixed order.
        pool = await session.scalar(
            select(ModelBudgetPool)
            .where(
                ModelBudgetPool.tenant_id == tenant,
                ModelBudgetPool.profile_key == "m3-acceptance-v1",
            )
            # Serialize balance changes without conflicting with the FK key-share
            # held by a different Task's newly allocated account. Pool keys never
            # change; FOR NO KEY UPDATE retains exclusive balance serialization.
            .with_for_update(key_share=True)
        )
        if pool is None:
            raise ResourceNotFound("Approved model funding pool is unavailable")
        accounts = tuple(
            (
                await session.scalars(
                    select(ModelBudgetAccount)
                    .where(
                        ModelBudgetAccount.tenant_id == tenant,
                        ModelBudgetAccount.id.in_(identities),
                        ModelBudgetAccount.profile_key == pool.profile_key,
                    )
                    .order_by(ModelBudgetAccount.id)
                    .with_for_update()
                )
            ).all()
        )
        if len(accounts) != 4 or {a.kind for a in accounts} != {"total", "daily", "round", "task"}:
            raise InvalidMutation("All four concrete budget accounts are required")
        return accounts

    async def reserve(
        self, tenant: UUID, operation_id: UUID, request_hash: str, amount: Decimal
    ) -> ReservationFact:
        async with self._sessions() as session, session.begin():
            return await self.reserve_in_session(
                session, tenant, operation_id, request_hash, amount
            )

    async def reserve_in_session(
        self,
        session: AsyncSession,
        tenant: UUID,
        operation_id: UUID,
        request_hash: str,
        amount: Decimal,
    ) -> ReservationFact:
        """Same primitive in the caller's transaction; operation and funds commit together."""
        amount = money(amount)
        _, grant = await self._operation(session, tenant, operation_id, request_hash)
        existing = await session.scalar(
            select(ModelBudgetReservation).where(
                ModelBudgetReservation.tenant_id == tenant,
                ModelBudgetReservation.operation_id == operation_id,
            )
        )
        if existing is not None:
            linked = tuple(
                (
                    await session.scalars(
                        select(ModelBudgetReservationAccount.account_id).where(
                            ModelBudgetReservationAccount.tenant_id == tenant,
                            ModelBudgetReservationAccount.reservation_id == existing.id,
                        )
                    )
                ).all()
            )
            if (
                existing.request_hash != request_hash
                or existing.amount != amount
                or set(linked) != set(grant.account_ids)
            ):
                raise IdempotencyConflict("Existing reservation differs from this request")
            return _fact(existing)
        accounts = await self._accounts(session, tenant, grant.account_ids)
        if self._test_costs is not None:
            # The funding root is locked: an actual bill cannot race this check.
            await self._test_costs.assert_available(session, tenant)
        # Calculate every balance before changing any ORM row.
        balances = []
        for account in accounts:
            try:
                balances.append(_balance(account).reserve(amount))
            except BudgetExhausted:
                if self._observation is not None:
                    try:
                        self._observation.refused(cast(BudgetAccountKind, account.kind))
                    except Exception:
                        _observation_unavailable()
                raise
        reservation = ModelBudgetReservation(
            id=uuid4(),
            tenant_id=tenant,
            operation_id=operation_id,
            request_hash=request_hash,
            amount=amount,
            state="held",
            revision=1,
        )
        session.add(reservation)
        await session.flush()
        for account, balance in zip(accounts, balances, strict=True):
            _set_balance(account, balance)
            session.add(
                ModelBudgetReservationAccount(
                    tenant_id=tenant, reservation_id=reservation.id, account_id=account.id
                )
            )
        await _event(session, grant, reservation, "reserved")
        return _fact(reservation)

    async def mark_sending(self, tenant: UUID, operation_id: UUID, request_hash: str) -> bool:
        """One durable transition before I/O; false means never send again through this claim."""
        async with self._sessions() as session, session.begin():
            return await self.mark_sending_in_session(session, tenant, operation_id, request_hash)

    async def mark_sending_in_session(
        self,
        session: AsyncSession,
        tenant: UUID,
        operation_id: UUID,
        request_hash: str,
    ) -> bool:
        """Commit a first send and its purpose-specific journal in the same transaction."""
        _, grant = await self._operation(session, tenant, operation_id, request_hash)
        row = await _reservation(session, tenant, operation_id)
        if row.state != "held" or row.sent_at is not None:
            return False
        row.sent_at = datetime.now(UTC)
        await _event(session, grant, row, "sending")
        return True

    async def mark_unknown(
        self, tenant: UUID, operation_id: UUID, request_hash: str
    ) -> ReservationFact:
        async with self._sessions() as session, session.begin():
            _, grant = await self._operation(session, tenant, operation_id, request_hash)
            row = await _reservation(session, tenant, operation_id)
            if row.sent_at is None or row.state not in {"held", "pending"}:
                raise InvalidMutation("Only a sent unresolved call can retain pending cost")
            if row.state != "pending":
                row.state = "pending"
                await _event(session, grant, row, "unknown")
            return _fact(row)

    async def release_unsent(
        self, tenant: UUID, operation_id: UUID, request_hash: str
    ) -> ReservationFact:
        async with self._sessions() as session, session.begin():
            if self._unsent_releases is None:
                _, grant = await self._operation(session, tenant, operation_id, request_hash)
            else:
                operation = await self._locked_operation(
                    session, tenant, operation_id, request_hash
                )
                grant = await self._unsent_releases.verify(session, operation)
                if (
                    grant.context.tenant_id != tenant
                    or len(grant.account_ids) != 4
                    or len(set(grant.account_ids)) != 4
                ):
                    raise InvalidMutation("Unsent release has an invalid original account graph")
                await _scope(session, operation, grant)
            row = await _reservation(session, tenant, operation_id)
            if row.state == "released":
                return _fact(row)
            if row.sent_at is not None or row.state != "held":
                raise InvalidMutation("Sent or unknown cost cannot be released as zero")
            accounts = await self._accounts(session, tenant, grant.account_ids)
            for account in accounts:
                _set_balance(account, _balance(account).release_unsent(row.amount))
            row.state = "released"
            session.add(
                ModelBudgetSettlement(
                    id=uuid4(),
                    tenant_id=tenant,
                    reservation_id=row.id,
                    kind="unsent_release",
                    amount=Decimal("0"),
                    proof_hash=row.request_hash,
                )
            )
            await _event(session, grant, row, "released")
            return _fact(row)

    async def record_charge(
        self,
        tenant: UUID,
        operation_id: UUID,
        request_hash: str,
        evidence_id: UUID,
        actual_amount: Decimal,
        *,
        additional: bool = False,
    ) -> ReservationFact:
        """Settle verified receipts despite cancellation; preserve each additional charge."""
        actual_amount = money(actual_amount)
        async with self._sessions() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"model-budget:{tenant}:{operation_id}"},
            )
            row = await _reservation(session, tenant, operation_id)
            if row.request_hash != request_hash or row.sent_at is None:
                raise InvalidMutation("Charge is not bound to a sent reservation")
            evidence = await session.scalar(
                select(Evidence).where(Evidence.tenant_id == tenant, Evidence.id == evidence_id)
            )
            if evidence is None or evidence.verification_status != "verified":
                raise InvalidMutation("A real verified receipt Evidence is required")
            grant = await self._admission.verify_charge(
                session, row, evidence, actual_amount, additional=additional
            )
            if grant.context.tenant_id != tenant:
                raise InvalidMutation("Receipt collector tenant does not match")
            linked = tuple(
                (
                    await session.scalars(
                        select(ModelBudgetReservationAccount.account_id).where(
                            ModelBudgetReservationAccount.tenant_id == tenant,
                            ModelBudgetReservationAccount.reservation_id == row.id,
                        )
                    )
                ).all()
            )
            operation = await session.scalar(
                select(ActivityOperation).where(
                    ActivityOperation.tenant_id == tenant,
                    ActivityOperation.operation_id == operation_id,
                )
            )
            if operation is None:
                raise ResourceNotFound("Charge operation is unavailable")
            if operation.request_hash != request_hash:
                raise IdempotencyConflict("Charge operation hash differs")
            await _scope(session, operation, grant)
            if set(grant.account_ids) != set(linked):
                raise InvalidMutation("Receipt admission differs from original account graph")
            kind = "additional" if additional else "primary"
            previous = await session.scalar(
                select(ModelBudgetSettlement).where(
                    ModelBudgetSettlement.tenant_id == tenant,
                    ModelBudgetSettlement.reservation_id == row.id,
                    ModelBudgetSettlement.evidence_id == evidence.id,
                )
            )
            if previous is not None:
                if (
                    previous.amount != actual_amount
                    or previous.kind != kind
                    or previous.proof_hash != evidence.checksum
                ):
                    raise IdempotencyConflict("Receipt proof was reused with different cost")
                return _fact(row)
            calculation = await session.scalar(
                select(ModelBudgetSettlement).where(
                    ModelBudgetSettlement.tenant_id == tenant,
                    ModelBudgetSettlement.reservation_id == row.id,
                    ModelBudgetSettlement.kind == "test_calculation",
                )
            )
            primary = await session.scalar(
                select(ModelBudgetSettlement).where(
                    ModelBudgetSettlement.tenant_id == tenant,
                    ModelBudgetSettlement.reservation_id == row.id,
                    ModelBudgetSettlement.kind == "primary",
                )
            )
            if (additional and (row.state != "settled" or primary is None)) or (
                not additional
                and (
                    primary is not None
                    or (
                        row.state not in {"held", "pending"}
                        and not (row.state == "settled" and calculation is not None)
                    )
                )
            ):
                raise InvalidMutation("Charge kind does not match the settlement history")
            accounts = await self._accounts(session, tenant, linked)
            for account in accounts:
                _set_balance(
                    account,
                    _balance(account).replace_calculation(calculation.amount, actual_amount)
                    if calculation is not None and not additional
                    else _balance(account).settle(
                        Decimal("0") if additional else row.amount, actual_amount
                    ),
                )
            session.add(
                ModelBudgetSettlement(
                    id=uuid4(),
                    tenant_id=tenant,
                    reservation_id=row.id,
                    kind=kind,
                    amount=actual_amount,
                    proof_hash=evidence.checksum,
                    evidence_id=evidence.id,
                )
            )
            row.state = "settled"
            # Receipt admission is separate from permission to apply a decision to a live Task.
            await _event(
                session,
                grant,
                row,
                kind,
                actual_amount,
                proof_hash=hashlib.sha256(
                    f"{evidence.id}:{evidence.checksum}".encode()
                ).hexdigest(),
            )
            result = _fact(row)

        # Only a new, verified charge after a successful commit is observed.
        # An idempotent return above, a rollback or an uncertain commit cannot
        # invent a successful settlement. A metric failure cannot trigger retry.
        if self._observation is not None:
            try:
                self._observation.settled(cast(BudgetSettlementKind, kind), actual_amount)
            except Exception:
                _observation_unavailable()
        return result

    async def record_test_cost(
        self, tenant: UUID, operation_id: UUID, request_hash: str
    ) -> ReservationFact:
        """Resolve the original hold by a verified test calculation, never an actual bill."""
        if self._test_costs is None:
            raise InvalidMutation("Test cost settlement is disabled")
        async with self._sessions() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"model-budget:{tenant}:{operation_id}"},
            )
            row = await _reservation(session, tenant, operation_id)
            if row.request_hash != request_hash:
                raise IdempotencyConflict("Test calculation request hash differs")
            grant, evidence, amount = await self._test_costs.verify(session, row)
            amount = money(amount)
            if evidence.tenant_id != tenant or grant.context.tenant_id != tenant:
                raise InvalidMutation("Test calculation collector tenant differs")
            operation = await session.get(ActivityOperation, (tenant, operation_id))
            if operation is None or operation.request_hash != request_hash:
                raise InvalidMutation("Test calculation operation differs")
            await _scope(session, operation, grant)
            linked = tuple(
                await session.scalars(
                    select(ModelBudgetReservationAccount.account_id).where(
                        ModelBudgetReservationAccount.tenant_id == tenant,
                        ModelBudgetReservationAccount.reservation_id == row.id,
                    )
                )
            )
            if len(linked) != 4 or len(set(linked)) != 4 or set(linked) != set(grant.account_ids):
                raise InvalidMutation("Test calculation original account graph differs")
            previous = await session.scalar(
                select(ModelBudgetSettlement).where(
                    ModelBudgetSettlement.tenant_id == tenant,
                    ModelBudgetSettlement.reservation_id == row.id,
                    ModelBudgetSettlement.kind == "test_calculation",
                )
            )
            if previous is not None:
                if (previous.evidence_id, previous.proof_hash, previous.amount) != (
                    evidence.id,
                    evidence.checksum,
                    amount,
                ):
                    raise IdempotencyConflict("Test calculation proof was reused differently")
                return _fact(row)
            primary = await session.scalar(
                select(ModelBudgetSettlement).where(
                    ModelBudgetSettlement.tenant_id == tenant,
                    ModelBudgetSettlement.reservation_id == row.id,
                    ModelBudgetSettlement.kind == "primary",
                )
            )
            accounts = await self._accounts(session, tenant, linked)
            if primary is None:
                if row.state not in {"held", "pending"}:
                    raise InvalidMutation("Test calculation has no original unresolved hold")
                balances = tuple(_balance(a).settle(row.amount, amount) for a in accounts)
                for account, balance in zip(accounts, balances, strict=True):
                    _set_balance(account, balance)
            elif row.state != "settled":
                raise InvalidMutation("Actual settlement state differs")
            session.add(
                ModelBudgetSettlement(
                    id=uuid4(),
                    tenant_id=tenant,
                    reservation_id=row.id,
                    kind="test_calculation",
                    amount=amount,
                    evidence_id=evidence.id,
                    proof_hash=evidence.checksum,
                )
            )
            row.state = "settled"
            await _event(
                session,
                grant,
                row,
                "test_calculated",
                calculated=amount,
                proof_hash=hashlib.sha256(
                    f"{evidence.id}:{evidence.checksum}".encode()
                ).hexdigest(),
            )
            return _fact(row)


def _observation_unavailable() -> None:
    # Even a failing log handler cannot replace a refusal or undo a commit.
    with suppress(Exception):
        logging.getLogger(__name__).warning("model_budget_observation_unavailable")


async def _reservation(
    session: AsyncSession, tenant: UUID, operation: UUID
) -> ModelBudgetReservation:
    row = await session.scalar(
        select(ModelBudgetReservation)
        .where(
            ModelBudgetReservation.tenant_id == tenant,
            ModelBudgetReservation.operation_id == operation,
        )
        .with_for_update()
    )
    if row is None:
        raise ResourceNotFound("Budget reservation not found")
    return row


def _fact(row: ModelBudgetReservation) -> ReservationFact:
    return ReservationFact(row.id, row.operation_id, row.amount, row.state, row.sent_at)


def _balance(row: ModelBudgetAccount) -> BudgetBalance:
    return BudgetBalance(row.limit_amount, row.held_amount, row.settled_amount)


def _set_balance(row: ModelBudgetAccount, value: BudgetBalance) -> None:
    row.held_amount, row.settled_amount = value.held, value.settled


async def _event(
    session: AsyncSession,
    grant: BudgetGrant,
    row: ModelBudgetReservation,
    event: str,
    actual: Decimal | None = None,
    *,
    proof_hash: str = "",
    calculated: Decimal | None = None,
) -> None:
    identity = hashlib.sha256(f"{row.id}:{event}:{proof_hash}".encode()).hexdigest()
    if event != "reserved":
        row.revision += 1
    body = {
        "reservation_id": str(row.id),
        "state": row.state,
        "amount": str(row.amount),
        "actual_amount": str(actual) if actual is not None else None,
        "proof_hash": proof_hash,
    }
    if calculated is not None:
        body.update(calculated_amount_cny=str(calculated), actual_cost_status="unknown")
    metadata = MutationMetadata(
        action=f"model_budget:{event}",
        reason="Controlled Model Gateway budget fact",
        idempotency_key=f"budget:{identity}",
        request_digest=payload_checksum(body),
        policy_versions=grant.policy_versions,
    )
    await append_change(
        session,
        context=grant.context,
        metadata=metadata,
        object_type="model_budget_reservation",
        object_id=row.id,
        object_version=row.revision,
        result={
            "state": row.state,
            "amount": str(row.amount),
            "actual_amount": str(actual) if actual is not None else None,
            **(
                {"calculated_amount_cny": str(calculated), "actual_cost_status": "unknown"}
                if calculated is not None
                else {}
            ),
        },
        before=None,
        organization_id=grant.organization_id,
        workspace_id=grant.workspace_id,
    )


async def _scope(session: AsyncSession, operation: ActivityOperation, grant: BudgetGrant) -> None:
    task = await session.scalar(
        select(Task).where(Task.tenant_id == operation.tenant_id, Task.id == operation.task_id)
    )
    if (
        task is None
        or (
            (operation.operation_type, operation.target_type, operation.target_id)
            not in {
                ("model_call", "employee_release", task.employee_release_id),
                (CALIBRATION_OPERATION, "task", task.id),
            }
        )
        or (grant.organization_id, grant.workspace_id) != (task.organization_id, task.workspace_id)
    ):
        raise InvalidMutation("Budget scope differs from its concrete Task and Release")
