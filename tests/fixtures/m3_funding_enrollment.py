"""Actual enrollment/policy code with explicit IAM lookup and SQL transaction doubles."""

from dataclasses import replace
from typing import Any, cast
from uuid import uuid4

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
    PolicyGrant,
    ScopeType,
    evaluate,
    policy_checksum,
)
from gridcrew_application.model_budget_enrollment import ModelBudgetEnrollmentService
from gridcrew_domain import ActorType
from gridcrew_persistence.model_budget_enrollment import SqlModelBudgetEnrollmentStore
from gridcrew_persistence.models import OutboxEvent, Principal, Tenant, TenantMembership
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class FundingTransaction:
    def __init__(self, f: "FundingFixture") -> None:
        self.f = f

    async def __aenter__(self) -> None:
        self.before = {kind: list(rows) for kind, rows in self.f.rows.items()}

    async def __aexit__(self, error: object, *_: object) -> None:
        if error is None:
            try:
                await self.f.flush()
            except Exception:
                self.f.rows, self.f.pending = self.before, []
                raise
        else:
            self.f.rows, self.f.pending = self.before, []


class FundingFixture:
    def __init__(self, *, environment: str = "test") -> None:
        self.context = ActorContext(
            uuid4(),
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            uuid4(),
            uuid4(),
            correlation_id="software-funding",
            trace_id="b" * 32,
        )
        c = self.context
        self.subject = AuthorizationSubject(
            c.principal_id,
            c.actor_type,
            c.authentication_method,
            c.tenant_id,
            "software-funding",
            c.correlation_id,
            c.trace_id,
        )
        actions = ("model_policy:manage",)
        self.grant = PolicyGrant(
            uuid4(),
            1,
            "allow",
            actions,
            {},
            1,
            policy_checksum(effect="allow", actions=actions, conditions={}),
            ScopeType.TENANT,
        )
        self.grants: tuple[PolicyGrant, ...] = (self.grant,)
        self.auth_calls: list[dict[str, Any]] = []
        self.rows: dict[type[Any], list[Any]] = {
            Tenant: [Tenant(id=c.tenant_id, status="active")],
            Principal: [Principal(id=c.principal_id, status="active", actor_type="human")],
            TenantMembership: [
                TenantMembership(
                    id=c.membership_id,
                    tenant_id=c.tenant_id,
                    principal_id=c.principal_id,
                    status="active",
                )
            ],
        }
        self.pending: list[Any] = []
        self.flushes = 0
        self.fail_at_flush: int | None = None
        self.store = SqlModelBudgetEnrollmentStore(cast(async_sessionmaker[AsyncSession], self))
        self.service = ModelBudgetEnrollmentService(
            cast(AuthorizationService, self), self.store, environment=environment
        )

    async def authorize(self, **args: Any) -> Any:
        self.auth_calls.append(args)
        return replace(self.context), evaluate(
            AuthorizationSnapshot(self.context, self.grants), args["request"], args["resource"]
        )

    def __call__(self) -> "FundingFixture":
        return self

    async def __aenter__(self) -> "FundingFixture":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    def begin(self) -> FundingTransaction:
        return FundingTransaction(self)

    async def execute(self, *_: object) -> None:
        pass

    async def get(self, cls: type[Any], identity: Any) -> Any:
        return next(
            (
                r
                for r in self.rows.get(cls, [])
                if tuple(getattr(r, c.key) for c in cls.__mapper__.primary_key) == (identity,)
            ),
            None,
        )

    async def scalar(self, query: Any) -> Any:
        cls = query.column_descriptions[0]["entity"]
        args = query.compile().params
        if cls is TenantMembership:
            return next(
                (
                    r
                    for r in self.rows.get(cls, [])
                    if r.tenant_id == args["tenant_id_1"]
                    and r.principal_id == args["principal_id_1"]
                ),
                None,
            )
        assert cls is OutboxEvent
        return next(
            (
                r
                for r in self.rows.get(cls, [])
                if r.tenant_id == args["tenant_id_1"]
                and r.idempotency_key == args["idempotency_key_1"]
            ),
            None,
        )

    def add(self, row: Any) -> None:
        self.pending.append(row)

    async def flush(self) -> None:
        self.flushes += 1
        if self.flushes == self.fail_at_flush:
            raise RuntimeError("synthetic funding storage failure")
        for row in self.pending:
            self.rows.setdefault(type(row), []).append(row)
        self.pending = []
