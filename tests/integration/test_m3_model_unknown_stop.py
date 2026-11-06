"""Real PG journal locking/unknown stop; fixed IAM/budget/audit ports are not live model proof.

Owned migrated metadata clones isolate actual claim/send/receipt SQL and locks.
They deliberately omit graph triggers/FKs; existing full graph gates remain mandatory.
These tests do not send HTTP, run Temporal, settle money or prove supplier results.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

import pytest
from gridcrew_application import ActorContext, AuthenticationMethod, InvalidMutation
from gridcrew_application.model_call_identity import (
    model_call_key,
    model_operation_id,
    model_request_hash,
)
from gridcrew_contracts.gateways import (
    CallCost,
    GatewayError,
    ModelCallInputs,
    ModelCallReceipt,
    ModelCallRequest,
    TokenUsage,
)
from gridcrew_contracts.model_sending import ModelAttemptClaim
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain import ActorType
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_models import ModelBudgetReservation
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallSendBinding,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_calls import ModelCallOutcomeUnknown, SqlModelCallJournal
from gridcrew_persistence.models import ActivityOperation, Task
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from tests.fixtures.m3_model_sending import prepared_exchange
from tests.integration.test_m3_evaluation_dispatch_backpressure import (
    Fixture,
    assigned,
    fixture,
    unknown,
)
from tests.integration.test_m3_registry_migrations import owned_runtime_url

pytestmark = pytest.mark.integration
EXTRA_TABLES = ("model_budget_reservations", "model_call_send_bindings")


@dataclass
class Ports:
    f: Fixture
    target: ModelTargetDescriptor
    receipt_entered: asyncio.Event | None = None
    receipt_release: asyncio.Event | None = None
    observed_states: list[tuple[str, str]] | None = None

    async def authorize(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        stage: Literal["register", "claim", "send", "receipt", "retry", "reuse"],
        receipt: ModelCallReceipt | None = None,
    ) -> BudgetGrant:
        if stage == "receipt" and self.receipt_entered is not None:
            assert receipt is not None and self.receipt_release is not None
            self.receipt_entered.set()
            await self.receipt_release.wait()
        if self.observed_states is not None and stage in {"claim", "send"}:
            # This identity-map read catches a stale header retained across the Run lock wait.
            row = await session.scalar(
                select(ModelCall).where(
                    ModelCall.tenant_id == request.context.scope.tenant_id,
                    ModelCall.operation_id == model_operation_id(request),
                )
            )
            assert row is not None
            self.observed_states.append((stage, row.state))
        c = request.context
        return BudgetGrant(
            ActorContext(
                c.actor_principal_id,
                ActorType.SERVICE,
                AuthenticationMethod.TRUSTED_SYSTEM,
                c.scope.tenant_id,
                uuid4(),
                correlation_id="PG-port",
                trace_id="a" * 32,
            ),
            (),
            c.scope.organization_id,
            c.scope.workspace_id,
            (),
            task_model_call_limit=6,
            allowed_model_targets=(self.target.target_key,),
            model_policy_definition=ModelPolicyDefinition(name="PG authority port, not IAM"),
            verified_targets=(self.target,),
        )

    def journal(self, engine: AsyncEngine | None = None) -> SqlModelCallJournal:
        return SqlModelCallJournal(
            async_sessionmaker(engine or self.f.engine, expire_on_commit=False), self
        )


async def no_event(*args: object, **kwargs: object) -> None:
    """Explicit audit/budget port: this gate asserts call facts, not audit or accounting."""


@pytest.fixture(autouse=True)
def event_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("gridcrew_persistence.model_calls._call_event", no_event)
    monkeypatch.setattr("gridcrew_persistence.model_calls.budget_event", no_event)


async def new_call(f: Fixture, task: UUID) -> tuple[ModelCallRequest, UUID, Ports]:
    template, _ = prepared_exchange()
    scope = template.request.context.scope.model_copy(
        update={
            "tenant_id": f.ids["tenant"],
            "organization_id": f.ids["organization"],
            "workspace_id": f.ids["workspace"],
        }
    )
    context = template.request.context.model_copy(
        update={
            "scope": scope,
            "owner_id": task,
            "actor_principal_id": f.ids["owner"],
            "release": template.request.context.release.model_copy(
                update={"object_id": f.ids["release"], "scope": scope}
            ),
        }
    )
    semantic = ModelCallInputs.model_validate(
        {
            **{
                key: value
                for key, value in template.request.model_dump().items()
                if key in ModelCallInputs.model_fields
            },
            "context": context,
            "policy": template.request.policy.model_copy(update={"scope": scope}),
            "deadline": datetime.now(UTC) + timedelta(seconds=180),
        }
    )
    request = ModelCallRequest(
        **semantic.model_dump(),
        call_key=model_call_key(semantic),
        request_hash=model_request_hash(semantic),
        budget_reservation_id=uuid4(),
    )
    call, operation = uuid4(), model_operation_id(request)
    async with async_sessionmaker(f.engine)() as s, s.begin():
        s.add(
            ActivityOperation(
                tenant_id=f.ids["tenant"],
                operation_id=operation,
                task_id=task,
                operation_type="model_call",
                target_type="employee_release",
                target_id=f.ids["release"],
                request_hash=request.request_hash,
                state="claimed",
                first_run_id=str(uuid4()),
                attempt_count=0,
            )
        )
        s.add(
            ModelBudgetReservation(
                id=request.budget_reservation_id,
                tenant_id=f.ids["tenant"],
                operation_id=operation,
                request_hash=request.request_hash,
                amount=Decimal("0.1"),
                state="held",
            )
        )
        s.add(
            ModelCall(
                id=call,
                tenant_id=f.ids["tenant"],
                operation_id=operation,
                call_key=request.call_key,
                model_policy_id=request.policy.object_id,
                model_policy_version=request.policy.version,
                request_hash=request.request_hash,
                request_body=request.model_dump(mode="json"),
                budget_reservation_id=request.budget_reservation_id,
                deadline=request.deadline,
                state="registered",
                fence=0,
                attempt_count=0,
            )
        )
    return request, call, Ports(f, template.target)


async def claim(ports: Ports, call: UUID) -> ModelAttemptClaim:
    result = await ports.journal().claim(
        ports.f.ids["tenant"], call, target_key=ports.target.target_key
    )
    assert result is not None
    return result


async def unchanged_unsent(
    f: Fixture, request: ModelCallRequest, call: UUID, *, claimed: bool
) -> None:
    async with async_sessionmaker(f.engine)() as s:
        row = await s.get(ModelCall, call)
        budget = await s.get(ModelBudgetReservation, request.budget_reservation_id)
        assert row is not None and budget is not None
        assert row.state == ("claimed" if claimed else "registered")
        assert row.attempt_count == (1 if claimed else 0) and budget.sent_at is None
        assert budget.state == "held" and budget.amount == Decimal("0.1")
        assert (
            await s.scalar(
                select(func.count())
                .select_from(ModelCallSendBinding)
                .where(ModelCallSendBinding.call_id == call)
            )
            == 0
        )


def receipt(request: ModelCallRequest, ports: Ports, *, unknown_result: bool) -> ModelCallReceipt:
    now = datetime.now(UTC)
    return ModelCallReceipt(
        call_key=request.call_key,
        request_hash=request.request_hash,
        attempt=1,
        outcome="unknown" if unknown_result else "failed",
        provider_key=ports.target.provider_profile,
        requested_target=ports.target.target_key,
        sent_at=now - timedelta(milliseconds=1),
        received_at=None if unknown_result else now,
        usage=TokenUsage(),
        cost=CallCost(status="unknown"),
        error=GatewayError(
            category="outcome_unknown" if unknown_result else "validation",
            reason_code="model.timeout" if unknown_result else "model.semantic_validation_required",
        ),
    )


@pytest.mark.parametrize("attempt_only", [False, True])
@pytest.mark.parametrize("stage", ["claim", "send"])
async def test_same_run_explicit_unknown_blocks_new_claim_and_already_claimed_send(
    stage: str, attempt_only: bool
) -> None:
    async with fixture(extra_tables=EXTRA_TABLES) as f:
        _, tasks = await assigned(f, count=2)
        request, call, ports = await new_call(f, tasks[0])
        pending = await claim(ports, call) if stage == "send" else None
        await unknown(f, tasks[1], attempt_only=attempt_only)
        with pytest.raises(InvalidMutation, match="Evaluation model sending stopped"):
            if pending is None:
                await claim(ports, call)
            else:
                await ports.journal().mark_sending(pending)
        await unchanged_unsent(f, request, call, claimed=pending is not None)


@pytest.mark.parametrize("stage", ["claim", "send"])
@pytest.mark.parametrize(
    "category,reason,stopped",
    [
        ("permanent_dependency", "wire.http_response_error", True),
        ("transient_dependency", "wire.http_response_error", False),
        ("validation", "model.semantic_validation_required", False),
    ],
)
async def test_received_provider_failure_stops_dispatch_and_sending_without_marking_unknown(
    stage: str, category: str, reason: str, stopped: bool
) -> None:
    """Real receipt/Run-lock predicates; synthetic transport/IAM/budget ports send no HTTP."""
    async with fixture(extra_tables=EXTRA_TABLES) as f:
        run, tasks = await assigned(f, count=2)
        request, call, ports = await new_call(f, tasks[0])
        pending = await claim(ports, call) if stage == "send" else None
        failed_request, failed_call, failed_ports = await new_call(f, tasks[1])
        failed_claim = await claim(failed_ports, failed_call)
        assert await failed_ports.journal().mark_sending(failed_claim)
        response = receipt(failed_request, failed_ports, unknown_result=False).model_copy(
            update={
                "error": GatewayError.model_validate({"category": category, "reason_code": reason})
            }
        )
        await failed_ports.journal().append_receipt(f.ids["tenant"], failed_call, response)
        async with async_sessionmaker(f.engine)() as s:
            received = await s.get(ModelCall, failed_call)
            assert received is not None and received.state == "received"
        if stopped:
            assert await f.claim(run) == ()
            with pytest.raises(InvalidMutation, match="permanent provider failure"):
                if pending is None:
                    await claim(ports, call)
                else:
                    await ports.journal().mark_sending(pending)
            await unchanged_unsent(f, request, call, claimed=pending is not None)
        elif pending is None:
            assert await claim(ports, call)
        else:
            assert await ports.journal().mark_sending(pending)


@pytest.mark.parametrize("ordinary", [False, True])
async def test_unknown_in_another_run_does_not_block_other_run_or_ordinary_task(
    ordinary: bool,
) -> None:
    async with fixture(extra_tables=EXTRA_TABLES) as f:
        _, blocked = await assigned(f, count=1)
        await unknown(f, blocked[0], attempt_only=False)
        if ordinary:
            task = uuid4()
            async with async_sessionmaker(f.engine)() as s, s.begin():
                s.add(
                    Task(
                        id=task,
                        tenant_id=f.ids["tenant"],
                        business_key=uuid4().hex,
                        organization_id=f.ids["organization"],
                        workspace_id=f.ids["workspace"],
                        requester_principal_id=f.ids["owner"],
                        owner_principal_id=f.ids["owner"],
                        employee_release_id=f.ids["release"],
                        goal="PG ordinary Task port",
                        risk_level="low",
                        input_manifest={},
                        input_digest="a" * 64,
                        version=1,
                    )
                )
        else:
            _, other = await assigned(f, count=1)
            task = other[0]
        _, call, ports = await new_call(f, task)
        pending = await claim(ports, call)
        assert await ports.journal().mark_sending(pending)


async def test_unknown_run_still_records_late_receipt_and_preserves_budget() -> None:
    async with fixture(extra_tables=EXTRA_TABLES) as f:
        _, tasks = await assigned(f, count=2)
        request, call, ports = await new_call(f, tasks[0])
        assert await ports.journal().mark_sending(await claim(ports, call))
        await unknown(f, tasks[1], attempt_only=True)
        old = receipt(request, ports, unknown_result=True)
        old_id = await ports.journal().append_receipt(f.ids["tenant"], call, old)
        late = receipt(request, ports, unknown_result=False)
        late_id = await ports.journal().append_receipt(f.ids["tenant"], call, late)
        assert (
            await ports.journal().append_receipt(f.ids["tenant"], call, late) == late_id != old_id
        )
        async with async_sessionmaker(f.engine)() as s:
            budget = await s.get(ModelBudgetReservation, request.budget_reservation_id)
            assert (
                budget is not None and budget.state == "pending" and budget.amount == Decimal("0.1")
            )
            assert (
                await s.scalar(
                    select(func.count())
                    .select_from(ModelCallStoredReceipt)
                    .where(ModelCallStoredReceipt.call_id == call)
                )
                == 2
            )
            row = await s.get(ModelCall, call)
            assert row is not None and row.state == "received"


async def wait_for_run_lock(f: Fixture, application: str) -> None:
    """Observe an actual PG blocked backend instead of assuming a sleep proves exclusion."""
    async with asyncio.timeout(5):
        while True:
            async with f.engine.connect() as c:
                blocked = await c.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE application_name=:name AND wait_event_type='Lock' "
                        "AND cardinality(pg_blocking_pids(pid))>0"
                    ),
                    {"name": application},
                )
            if blocked == 1:
                return
            await asyncio.sleep(0.02)


async def test_waiting_send_sees_committed_unknown_after_real_run_row_lock() -> None:
    async with fixture(extra_tables=EXTRA_TABLES) as f:
        _, tasks = await assigned(f, count=2)
        first, first_call, ports = await new_call(f, tasks[0])
        second, second_call, _ = await new_call(f, tasks[1])
        assert await ports.journal().mark_sending(await claim(ports, first_call))
        pending = await claim(ports, second_call)
        entered, release = asyncio.Event(), asyncio.Event()
        ports.receipt_entered, ports.receipt_release = entered, release
        async with f.engine.connect() as c:
            schema = await c.scalar(text("SELECT current_schema()"))
        name = "m3_unknown_wait_" + uuid4().hex
        engine = create_async_engine(
            owned_runtime_url(),
            isolation_level="REPEATABLE READ",
            connect_args={
                "server_settings": {"search_path": f'"{schema}",public', "application_name": name}
            },
        )
        writer = asyncio.create_task(
            ports.journal().append_receipt(
                f.ids["tenant"], first_call, receipt(first, ports, unknown_result=True)
            )
        )
        waiting = None
        try:
            await asyncio.wait_for(entered.wait(), 5)
            waiting = asyncio.create_task(ports.journal(engine).mark_sending(pending))
            await wait_for_run_lock(f, name)
            assert not waiting.done()
            release.set()
            await asyncio.wait_for(writer, 5)
            with pytest.raises(InvalidMutation, match="Evaluation model sending stopped"):
                await asyncio.wait_for(waiting, 5)
            await unchanged_unsent(f, second, second_call, claimed=True)
        finally:
            release.set()
            await asyncio.gather(
                writer, *([waiting] if waiting is not None else []), return_exceptions=True
            )
            await engine.dispose()


@pytest.mark.parametrize("stage", ["claim", "send"])
async def test_same_call_header_refreshes_after_unknown_receipt_commits(stage: str) -> None:
    """Same Call was pre-read as sending; its locked ORM row must become unknown."""
    async with fixture(extra_tables=EXTRA_TABLES) as f:
        _, tasks = await assigned(f, count=1)
        request, call, ports = await new_call(f, tasks[0])
        original = await claim(ports, call)
        assert await ports.journal().mark_sending(original)
        entered, release = asyncio.Event(), asyncio.Event()
        ports.receipt_entered, ports.receipt_release = entered, release
        ports.observed_states = []
        async with f.engine.connect() as c:
            schema = await c.scalar(text("SELECT current_schema()"))
        name = "m3_same_call_wait_" + uuid4().hex
        engine = create_async_engine(
            owned_runtime_url(),
            connect_args={
                "server_settings": {"search_path": f'"{schema}",public', "application_name": name}
            },
        )
        writer = asyncio.create_task(
            ports.journal().append_receipt(
                f.ids["tenant"], call, receipt(request, ports, unknown_result=True)
            )
        )
        waiting = None
        try:
            await asyncio.wait_for(entered.wait(), 5)
            journal = ports.journal(engine)
            waiting = (
                asyncio.create_task(
                    journal.claim(f.ids["tenant"], call, target_key=ports.target.target_key)
                )
                if stage == "claim"
                else asyncio.create_task(journal.mark_sending(original))
            )
            await wait_for_run_lock(f, name)
            assert not waiting.done()
            release.set()
            await asyncio.wait_for(writer, 5)
            if stage == "claim":
                with pytest.raises(ModelCallOutcomeUnknown):
                    await asyncio.wait_for(waiting, 5)
            else:
                assert not await asyncio.wait_for(waiting, 5)
            assert ports.observed_states == [(stage, "unknown")]
            async with async_sessionmaker(f.engine)() as session:
                row = await session.get(ModelCall, call)
                budget = await session.get(ModelBudgetReservation, request.budget_reservation_id)
                assert row is not None and row.state == "unknown" and row.attempt_count == 1
                assert (
                    budget is not None
                    and budget.state == "pending"
                    and budget.amount == Decimal("0.1")
                )
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(ModelCallSendBinding)
                        .where(ModelCallSendBinding.call_id == call)
                    )
                    == 1
                )
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(ModelCallStoredReceipt)
                        .where(ModelCallStoredReceipt.call_id == call)
                    )
                    == 1
                )
        finally:
            release.set()
            await asyncio.gather(
                writer, *([waiting] if waiting is not None else []), return_exceptions=True
            )
            await engine.dispose()
