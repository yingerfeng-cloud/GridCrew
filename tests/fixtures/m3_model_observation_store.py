"""Real policy/codec/journal composition with explicit SQL/blob/audit doubles, no native proof."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
    PolicyGrant,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.model_call_identity import model_operation_id
from gridcrew_application.policy import AuthorizationReader, SecurityAuditWriter
from gridcrew_contracts.gateways import ModelCallReceipt
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask, EvaluationRun
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_models import ModelBudgetAccount, ModelBudgetReservation
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallSendBinding,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_observations import (
    SqlModelTransportObservations,
)
from gridcrew_persistence.models import AuditEvent, Evidence, OutboxEvent, Task
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_model_observations import wire_fixture


class Blobs:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}
        self.meta: dict[str, tuple[str, str | None]] = {}
        self.reads = 0
        self.writes = 0
        self.corrupt = False

    def put_bytes(
        self, key: str, payload: bytes, *, media_type: str, checksum: str | None = None
    ) -> None:
        self.writes += 1
        self.data[key] = payload + b"wrong" if self.corrupt else payload
        self.meta[key] = (media_type, checksum)

    def head(self, key: str) -> Any:
        return SimpleNamespace(
            size_bytes=len(self.data[key]), media_type=self.meta[key][0], checksum=self.meta[key][1]
        )

    def get_bytes_bounded(self, key: str, max_bytes: int) -> bytes:
        self.reads += 1
        data = self.data[key]
        assert len(data) <= max_bytes
        return data


class ObservationStoreFixture:
    actions: tuple[str, ...] = ("evidence:create", "evidence:read", "execution:read")

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.context, self.body = wire_fixture()
        c = self.context
        r = c.request
        s = c.send
        self.call = ModelCall(
            id=s.call_id,
            tenant_id=s.tenant_id,
            operation_id=model_operation_id(r),
            call_key=r.call_key,
            request_hash=r.request_hash,
            request_body=r.model_dump(mode="json"),
            budget_reservation_id=r.budget_reservation_id,
            deadline=r.deadline,
            state="sending",
            attempt_count=1,
            fence=1,
            revision=3,
        )
        self.attempt = ModelCallAttempt(
            tenant_id=s.tenant_id,
            call_id=s.call_id,
            number=1,
            fence=1,
            claim_handle=uuid4(),
            owner_principal_id=r.context.actor_principal_id,
            target_key=s.target.target_key,
            sent_at=s.sent_at,
            state="sending",
            lease_until=r.deadline,
        )
        self.binding = ModelCallSendBinding(
            tenant_id=s.tenant_id,
            call_id=s.call_id,
            attempt_number=1,
            snapshot=s.model_dump(mode="json"),
            checksum=payload_checksum(s.model_dump(mode="json")),
        )
        self.task = Task(
            id=r.context.owner_id,
            tenant_id=s.tenant_id,
            organization_id=r.context.scope.organization_id,
            workspace_id=r.context.scope.workspace_id,
            employee_release_id=r.context.release.object_id,
            owner_principal_id=uuid4(),
        )
        self.reservation = ModelBudgetReservation(
            id=r.budget_reservation_id,
            tenant_id=s.tenant_id,
            operation_id=self.call.operation_id,
            request_hash=r.request_hash,
            sent_at=s.sent_at,
            state="held",
        )
        self.accounts = tuple(
            ModelBudgetAccount(
                id=uuid4(), tenant_id=s.tenant_id, profile_key="m3-acceptance-v1", kind=k
            )
            for k in ("total", "daily", "round", "task")
        )
        self.actor = ActorContext(
            uuid4(),
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            s.tenant_id,
            uuid4(),
            correlation_id="software-collector",
            trace_id="a" * 32,
        )
        self.collector = AuthorizationSubject(
            self.actor.principal_id,
            self.actor.actor_type,
            self.actor.authentication_method,
            s.tenant_id,
            "software",
            "software-collector",
            "a" * 32,
        )
        self.policy = PolicyGrant(
            uuid4(),
            1,
            "allow",
            self.actions,
            {},
            1,
            policy_checksum(effect="allow", actions=self.actions, conditions={}),
            ScopeType.WORKSPACE,
            workspace_scope=frozenset({self.task.workspace_id}),
        )
        self.grants: tuple[PolicyGrant, ...] = (self.policy,)
        self.evidence: dict[UUID, Evidence] = {}
        self.receipts: list[ModelCallStoredReceipt] = []
        self.audit: list[dict[str, object]] = []
        self.usage_events: list[AuditEvent | OutboxEvent] = []
        self.blobs = Blobs()
        auth = AuthorizationService(
            cast(AuthorizationReader, self), cast(SecurityAuditWriter, self)
        )
        self.authorization = auth
        self.proof = SqlModelTransportObservations(
            cast(async_sessionmaker[AsyncSession], self),
            auth,
            self.collector,
            self.blobs,
            normalize_transport_receipt,
            environment="test",
        )

        async def audit(_: object, **kwargs: Any) -> None:
            self.audit.append(kwargs)

        async def event(*_: object, **__: object) -> None:
            pass

        monkeypatch.setattr("gridcrew_persistence.model_observations.append_change", audit)
        monkeypatch.setattr("gridcrew_persistence.model_calls._call_event", event)
        monkeypatch.setattr("gridcrew_persistence.model_calls.budget_event", event)

    @asynccontextmanager
    async def __call__(self):  # type: ignore[no-untyped-def]
        yield self

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        yield self

    async def load(self, **_: object) -> AuthorizationSnapshot:
        return AuthorizationSnapshot(self.actor, self.grants)

    async def record_denial(self, **_: object) -> None:
        pass

    async def connection(self, *, execution_options: dict[str, str]) -> None:
        assert execution_options == {"isolation_level": "READ COMMITTED"}

    async def execute(self, query: Any, parameters: object) -> None:
        assert "pg_advisory_xact_lock" in str(query)

    async def scalar(self, query: Any) -> object:
        entity = query.column_descriptions[0].get("entity")
        if entity in {EvaluationCaseTask, EvaluationRun}:
            return None  # This software fixture is an ordinary Task, not an evaluation Run.
        if entity is ModelCall:
            return self.call
        if entity is Task:
            return self.task
        if entity is ModelBudgetReservation:
            return self.reservation
        if entity is ModelCallStoredReceipt:
            return self.receipts[-1] if self.receipts else None
        raise AssertionError(f"Unexpected software query {entity}")

    async def scalars(self, query: Any) -> object:
        if query.column_descriptions[0].get("entity") is ModelCallStoredReceipt:
            params = query.compile().params
            return tuple(
                row
                for row in self.receipts
                if all(
                    getattr(row, key.rsplit("_", 1)[0]) == value
                    for key, value in params.items()
                    if key != "param_1"
                )
            )[:3]
        assert query.column_descriptions[0]["entity"] is ModelBudgetAccount
        return self.accounts

    async def get(self, cls: type[Any], identity: object) -> object:
        if cls is ModelCallAttempt:
            return self.attempt
        if cls is ModelCallSendBinding:
            return self.binding
        if cls is Evidence:
            return self.evidence.get(cast(UUID, identity))
        if cls is ModelBudgetReservation:
            return self.reservation
        if cls is ModelCall:
            return self.call
        raise AssertionError(cls)

    def add(self, row: Any) -> None:
        if isinstance(row, (AuditEvent, OutboxEvent)):
            self.usage_events.append(row)
        elif isinstance(row, Evidence):
            self.evidence[row.id] = row
        elif isinstance(row, ModelCallSendBinding):
            self.binding = row
        elif isinstance(row, ModelCallStoredReceipt):
            row.created_at = datetime.now(UTC)
            self.receipts.append(row)
        else:
            raise AssertionError(type(row))

    def send_times(self) -> tuple[datetime | None, datetime | None]:
        return self.attempt.sent_at, self.reservation.sent_at

    async def flush(self) -> None:
        pass

    async def record(self) -> ModelCallReceipt:
        return await self.proof.record(self.context, self.body)

    async def verify(self, receipt: ModelCallReceipt) -> BudgetGrant:
        return await self.proof.verify_observation(
            cast(AsyncSession, self), self.context.request, receipt
        )
