"""Actual SQL/IAM algorithms over a reduced in-memory SQLite schema and explicit clock.

This is a software query/schema port. It does not run PostgreSQL migrations, its
transaction isolation or triggers, model calls, an external database or a browser.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from gridcrew_application import (
    ActorContext,
    AuthorizationService,
    AuthorizationSnapshot,
    ScopeType,
)
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.policy import PolicyGrant, policy_checksum
from gridcrew_application.publication_funding import PublicationFundingService
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetReservation,
    ModelBudgetReservationAccount,
    ModelBudgetSettlement,
)
from gridcrew_persistence.models import ActivityOperation, Task
from gridcrew_persistence.publication_funding import SqlPublicationFundingReader
from sqlalchemy import JSON, Column, MetaData, Table, create_engine, insert, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session

from tests.fixtures.m3_evaluation_runs import EvaluationRunFixture


class FundingSqlPort:
    def __init__(self) -> None:
        self.engine = create_engine("sqlite://")
        # Explicit calendar-function port; native PostgreSQL semantics remain unverified.
        connection = self.engine.raw_connection()

        def timezone(name: str, value: str | None) -> str | None:
            if value is None:
                return None
            instant = datetime.fromisoformat(value)
            return instant.replace(tzinfo=UTC).astimezone(ZoneInfo(name)).isoformat()

        connection.create_function("timezone", 2, timezone)
        connection.create_function(
            "to_char", 2, lambda value, pattern: None if value is None else str(value)[:10]
        )
        connection.close()
        schema = MetaData()
        models = [
            ModelBudgetPool,
            ModelBudgetAccount,
            ModelBudgetReservation,
            ModelBudgetReservationAccount,
            ModelBudgetSettlement,
        ]
        for model in models:
            Table(
                model.__tablename__,
                schema,
                *[Column(c.name, c.type) for c in model.__table__.columns],
            )
        for model, names in [
            (
                ActivityOperation,
                {
                    "operation_id",
                    "tenant_id",
                    "task_id",
                    "operation_type",
                    "target_type",
                    "target_id",
                    "request_hash",
                    "updated_at",
                    "external_receipt",
                },
            ),
            (Task, {"id", "tenant_id", "employee_release_id"}),
        ]:
            Table(
                model.__tablename__,
                schema,
                *[
                    Column(c.name, JSON() if c.name == "external_receipt" else c.type)
                    for c in model.__table__.columns
                    if c.name in names
                ],
            )
        schema.create_all(self.engine)
        self.schema = schema
        self.queries: list[str] = []
        self.transactions = 0
        self.clock = datetime(2026, 10, 21, tzinfo=UTC)
        with self.engine.begin() as c:
            tenant = UUID(int=1)
            c.execute(
                insert(ModelBudgetPool),
                {"profile_key": "m3-acceptance-v1", "tenant_id": tenant, "created_by": UUID(int=6)},
            )
            accounts = []
            for identity, kind, bucket, limit in [
                (10, "total", "total", "500"),
                (11, "daily", "daily:2026-10-21", "100"),
                (12, "round", "round:test", "30"),
                (13, "task", f"task:{UUID(int=15)}", "1"),
            ]:
                accounts.append(
                    {
                        "id": UUID(int=identity),
                        "tenant_id": tenant,
                        "profile_key": "m3-acceptance-v1",
                        "kind": kind,
                        "bucket_key": bucket,
                        "limit_amount": Decimal(limit),
                        "held_amount": Decimal("0"),
                        "settled_amount": Decimal("0.4"),
                    }
                )
            c.execute(insert(ModelBudgetAccount), accounts)
            c.execute(
                schema.tables[Task.__tablename__]
                .insert()
                .values(id=UUID(int=15), tenant_id=tenant, employee_release_id=UUID(int=102))
            )
            c.execute(
                schema.tables[ActivityOperation.__tablename__]
                .insert()
                .values(
                    operation_id=UUID(int=16),
                    tenant_id=tenant,
                    task_id=UUID(int=15),
                    operation_type="model_call",
                    target_type="employee_release",
                    target_id=UUID(int=102),
                    request_hash="a" * 64,
                )
            )
            c.execute(
                insert(ModelBudgetReservation),
                {
                    "id": UUID(int=17),
                    "tenant_id": tenant,
                    "operation_id": UUID(int=16),
                    "request_hash": "a" * 64,
                    "amount": Decimal("1"),
                    "revision": 1,
                    "state": "settled",
                    "sent_at": self.clock,
                    "created_at": self.clock,
                },
            )
            c.execute(
                insert(ModelBudgetReservationAccount),
                [
                    {"tenant_id": tenant, "reservation_id": UUID(int=17), "account_id": UUID(int=i)}
                    for i in (10, 11, 12, 13)
                ],
            )
            c.execute(
                insert(ModelBudgetSettlement),
                {
                    "id": UUID(int=18),
                    "tenant_id": tenant,
                    "reservation_id": UUID(int=17),
                    "kind": "primary",
                    "amount": Decimal("0.4"),
                    "proof_hash": "b" * 64,
                    "evidence_id": UUID(int=19),
                    "created_at": self.clock,
                },
            )

    def __call__(self) -> "FundingSqlPort":
        return self

    async def __aenter__(self) -> "FundingSqlPort":
        self.session = Session(self.engine, autoflush=False)
        return self

    async def __aexit__(self, *_: object) -> None:
        self.session.close()

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[None]:
        self.transactions += 1
        with self.session.begin():
            yield

    async def execute(self, query: Any) -> Any:
        sql = str(query)
        self.queries.append(sql)
        if sql.startswith("SET TRANSACTION"):
            assert sql == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            # SQLite cannot prove PostgreSQL repeatable-read isolation. Its actual
            # query-only switch still rejects accidental writes in this software port.
            self.session.connection().exec_driver_sql("PRAGMA query_only=ON")
            return None
        assert sql.startswith("SELECT") and "FOR UPDATE" not in sql
        return self.session.execute(query)

    async def scalar(self, query: Any) -> Any:
        sql = str(query)
        self.queries.append(sql)
        if "transaction_timestamp" in sql:
            return self.clock
        assert sql.startswith("SELECT") and "FOR UPDATE" not in sql
        return self.session.scalar(query)

    def mutate(self, model: Any, **values: Any) -> None:
        with self.engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA query_only=OFF")
            connection.execute(update(model).values(**values))

    def total_overrun_across_six_days(self) -> None:
        """501 isolated software charges: each day <=100, round <=30, Task <=1."""
        tenant = UUID(int=1)
        accounts: dict[UUID, dict[str, Any]] = {}
        operations, tasks, reservations, settlements, links = [], [], [], [], []

        def account(identity: UUID, kind: str, bucket: str, limit: str) -> None:
            accounts.setdefault(
                identity,
                {
                    "id": identity,
                    "tenant_id": tenant,
                    "profile_key": "m3-acceptance-v1",
                    "kind": kind,
                    "bucket_key": bucket,
                    "limit_amount": Decimal(limit),
                    "held_amount": Decimal("0"),
                    "settled_amount": Decimal("0"),
                },
            )

        total_id = UUID(int=10)
        account(total_id, "total", "total", "500")
        for index in range(501):
            day = index // 100
            sent = self.clock - timedelta(days=5 - day)
            task, operation, reservation, settlement = [
                UUID(int=start + index) for start in (10000, 20000, 30000, 40000)
            ]
            daily, round_id, task_account = (
                UUID(int=1000 + day),
                UUID(int=2000 + day * 4 + (index % 100) // 25),
                UUID(int=50000 + index),
            )
            fee = Decimal("1") if index < 500 else Decimal("0.00000001")
            account(daily, "daily", f"daily:{sent.date().isoformat()}", "100")
            account(round_id, "round", f"round:software-{round_id}", "30")
            account(task_account, "task", f"task:{task}", "1")
            for identity in (total_id, daily, round_id, task_account):
                accounts[identity]["settled_amount"] += fee
                links.append(
                    {"tenant_id": tenant, "reservation_id": reservation, "account_id": identity}
                )
            tasks.append({"tenant_id": tenant, "id": task, "employee_release_id": UUID(int=102)})
            request_hash = f"{index + 1:064x}"
            operations.append(
                {
                    "tenant_id": tenant,
                    "operation_id": operation,
                    "task_id": task,
                    "operation_type": "model_call",
                    "target_type": "employee_release",
                    "target_id": UUID(int=102),
                    "request_hash": request_hash,
                }
            )
            reservations.append(
                {
                    "tenant_id": tenant,
                    "id": reservation,
                    "operation_id": operation,
                    "request_hash": request_hash,
                    "amount": Decimal("1"),
                    "revision": 1,
                    "state": "settled",
                    "sent_at": sent,
                    "created_at": sent,
                }
            )
            settlements.append(
                {
                    "tenant_id": tenant,
                    "id": settlement,
                    "reservation_id": reservation,
                    "kind": "primary",
                    "amount": fee,
                    "proof_hash": request_hash,
                    "evidence_id": UUID(int=60000 + index),
                    "created_at": sent,
                }
            )
        with self.engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA query_only=OFF")
            for model in (
                ModelBudgetSettlement,
                ModelBudgetReservationAccount,
                ModelBudgetReservation,
                ModelBudgetAccount,
                ActivityOperation,
                Task,
            ):
                connection.execute(self.schema.tables[model.__tablename__].delete())
            for model, rows in (
                (ModelBudgetAccount, list(accounts.values())),
                (ActivityOperation, operations),
                (Task, tasks),
                (ModelBudgetReservation, reservations),
                (ModelBudgetSettlement, settlements),
                (ModelBudgetReservationAccount, links),
            ):
                connection.execute(self.schema.tables[model.__tablename__].insert(), rows)


class PublisherFixture:
    def __init__(self) -> None:
        self.f = EvaluationRunFixture()
        self.history = self.f.history
        self.sql = FundingSqlPort()
        self.reader = SqlPublicationFundingReader(cast(async_sessionmaker[AsyncSession], self.sql))
        self.subject = self.f.subject
        self.revoked = False
        self.automatic = False
        self.workspace_only = False
        self.denials: list[dict[str, Any]] = []
        self.authorization = AuthorizationService(cast(Any, self), cast(Any, self))
        self.assembly = cast(
            AssemblyDraftService, SimpleNamespace(get_candidate_history=self.candidate)
        )
        self.service = PublicationFundingService(self.authorization, self.assembly, self.reader)

    async def candidate(self, subject: Any, release_id: UUID) -> Any:
        from gridcrew_application import ResourceNotFound

        if (
            subject.tenant_id != self.subject.tenant_id
            or release_id != self.history.receipt.release_id
        ):
            raise ResourceNotFound("explicit scoped candidate port")
        return self.history

    async def load(self, **args: Any) -> AuthorizationSnapshot | None:
        if self.revoked or args["tenant_id"] != self.subject.tenant_id:
            return None
        organization = self.history.receipt.snapshot.scope.organization_id
        assert organization is not None
        context = ActorContext(
            args["principal_id"],
            args["actor_type"],
            args["authentication_method"],
            args["tenant_id"],
            UUID(int=9),
            organization_scope=frozenset({organization}),
            workspace_scope=frozenset({UUID(int=203)}),
            correlation_id=args["correlation_id"],
            trace_id=args["trace_id"],
        )
        grant = PolicyGrant(
            UUID(int=20),
            1,
            "allow",
            ("employee_release:publish",),
            {},
            1,
            policy_checksum(effect="allow", actions=("employee_release:publish",), conditions={}),
            ScopeType.WORKSPACE if self.workspace_only else ScopeType.ORGANIZATION,
            organization_scope=frozenset({organization}),
            workspace_scope=frozenset({UUID(int=203)}) if self.workspace_only else frozenset(),
            automatic_baseline=self.automatic,
        )
        return AuthorizationSnapshot(context, (grant,))

    async def record_denial(self, **args: Any) -> None:
        self.denials.append(args)
