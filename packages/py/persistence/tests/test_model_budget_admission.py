"""Isolated port ordering only; fake SQL sessions do not prove PG transactions or IAM."""

from decimal import Decimal
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
)
from gridcrew_domain import ActorType
from gridcrew_persistence.model_budget import BudgetGrant, SqlModelBudgetLedger
from gridcrew_persistence.model_budget_models import ModelBudgetReservation
from gridcrew_persistence.models import ActivityOperation, Evidence, Task
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class Session:
    def __init__(self, operation: ActivityOperation, task: Task) -> None:
        self.operation, self.task = operation, task
        self.rows = iter((operation, task))
        self.reads = 0

    async def execute(self, *_: object) -> None:
        return None

    async def scalar(self, _: object) -> ActivityOperation | Task:
        self.reads += 1
        return next(self.rows)


class Admission:
    def __init__(self, grant: BudgetGrant, *, denied: bool = False) -> None:
        self.grant, self.denied, self.calls = grant, denied, 0

    async def verify_operation(self, _: AsyncSession, __: ActivityOperation) -> BudgetGrant:
        self.calls += 1
        if self.denied:
            raise AuthorizationDenied("software test denial")
        return self.grant

    async def verify_charge(
        self,
        _: AsyncSession,
        __: ModelBudgetReservation,
        ___: Evidence,
        ____: Decimal,
        *,
        additional: bool,
    ) -> BudgetGrant:
        raise AssertionError("No cost collection expected in this software test")


def fixture() -> tuple[Session, Admission, SqlModelBudgetLedger]:
    tenant, organization, workspace, release, owner = (uuid4() for _ in range(5))
    operation = ActivityOperation(
        tenant_id=tenant,
        operation_id=uuid4(),
        task_id=uuid4(),
        target_type="employee_release",
        target_id=release,
        operation_type="model_call",
        request_hash="a" * 64,
    )
    task = Task(
        tenant_id=tenant,
        id=operation.task_id,
        organization_id=organization,
        workspace_id=workspace,
        employee_release_id=release,
    )
    context = ActorContext(
        owner,
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        tenant,
        uuid4(),
        correlation_id="unit",
        trace_id="a" * 32,
    )
    grant = BudgetGrant(
        context, tuple(uuid4() for _ in range(4)), organization, workspace, ("unit-policy:1",)
    )
    admission = Admission(grant)
    ledger = SqlModelBudgetLedger(cast(async_sessionmaker[AsyncSession], None), admission)
    return Session(operation, task), admission, ledger


async def test_denial_precedes_task_or_budget_queries() -> None:
    session, admission, ledger = fixture()
    admission.denied = True
    operation = session.operation
    session.rows = iter((operation,))
    with pytest.raises(AuthorizationDenied):
        await ledger._operation(
            cast(AsyncSession, session),
            operation.tenant_id,
            operation.operation_id,
            operation.request_hash,
        )
    assert session.reads == 1 and admission.calls == 1


async def test_wrong_operation_hash_never_reaches_admission() -> None:
    session, admission, ledger = fixture()
    operation = session.operation
    session.rows = iter((operation,))
    with pytest.raises(IdempotencyConflict):
        await ledger._operation(
            cast(AsyncSession, session), operation.tenant_id, operation.operation_id, "b" * 64
        )
    assert admission.calls == 0


async def test_admission_scope_must_match_concrete_task_release_before_holding() -> None:
    session, _admission, ledger = fixture()
    operation, task = session.operation, session.task
    task.employee_release_id = uuid4()
    session.rows = iter((operation, task))
    with pytest.raises(InvalidMutation):
        await ledger._operation(
            cast(AsyncSession, session),
            operation.tenant_id,
            operation.operation_id,
            operation.request_hash,
        )
    assert session.reads == 2
