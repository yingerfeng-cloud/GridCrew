"""Real PG bookkeeping with a test admission port; not provider/IAM/Temporal proof.

Pending: the user deferred Docker verification. No model or HTTP supplier is used.
"""

import asyncio
import hashlib
from decimal import Decimal
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    InvalidMutation,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.model_budget import BudgetExhausted
from gridcrew_persistence.model_budget import BudgetGrant, SqlModelBudgetLedger
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetReservation,
    ModelBudgetSettlement,
)
from gridcrew_persistence.models import ActivityOperation, Evidence, Task
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import owned_url

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def isolated_budget_database() -> None:
    """Each singleton acceptance-pool test starts with its own clean, guarded test schema."""
    engine = create_async_engine(owned_url())
    try:
        async with engine.begin() as connection:
            await connection.execute(text("DROP SCHEMA public CASCADE"))
            await connection.execute(text("CREATE SCHEMA public AUTHORIZATION gridcrew_migrator"))
            await connection.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
            await connection.execute(text("GRANT USAGE ON SCHEMA public TO gridcrew"))
            await connection.execute(
                text(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE gridcrew_migrator IN SCHEMA public "
                    "GRANT SELECT,INSERT,UPDATE ON TABLES TO gridcrew"
                )
            )
    finally:
        await engine.dispose()


class Admission:
    """Trusted synthetic test subject; production admission remains unimplemented/unwired."""

    def __init__(self, grant: BudgetGrant) -> None:
        self.grant = grant
        self.denied = False

    async def verify_operation(self, _: AsyncSession, __: ActivityOperation) -> BudgetGrant:
        if self.denied:
            raise AuthorizationDenied("test admission denied")
        return self.grant

    async def verify_charge(
        self, _: AsyncSession, __: object, ___: Evidence, ____: Decimal, *, additional: bool
    ) -> BudgetGrant:
        return self.grant


@pytest.mark.parametrize("calculation", [False, True])
async def test_atomic_holds_unknown_duplicate_extra_charges_and_immutable_history(
    context: Context,
    calculation: bool,
) -> None:
    ctx = context
    sessions = async_sessionmaker(ctx.engine, expire_on_commit=False)
    task_id = uuid4()
    operations = tuple(uuid4() for _ in range(7))
    request_hash = hashlib.sha256(b"synthetic budget transaction fixture").hexdigest()
    caps = {
        "total": Decimal("500"),
        "daily": Decimal("100"),
        "round": Decimal("30"),
        "task": Decimal("1"),
    }
    with pytest.raises(DBAPIError) as denied_creator:
        async with sessions() as session, session.begin():
            session.add(
                ModelBudgetPool(
                    profile_key="m3-acceptance-v1",
                    tenant_id=ctx.ids["tenant"],
                    created_by=ctx.other["owner"],
                )
            )
    assert "fk_model_budget_pool_creator" in str(denied_creator.value)
    accounts = tuple(
        ModelBudgetAccount(
            id=uuid4(),
            tenant_id=ctx.ids["tenant"],
            profile_key="m3-acceptance-v1",
            kind=kind,
            bucket_key="total" if kind == "total" else kind + ":synthetic",
            limit_amount=cap,
            held_amount=Decimal("0"),
            settled_amount=Decimal("0"),
        )
        for kind, cap in caps.items()
    )
    async with sessions() as session, session.begin():
        session.add(
            Task(
                id=task_id,
                tenant_id=ctx.ids["tenant"],
                organization_id=ctx.ids["organization"],
                workspace_id=ctx.ids["workspace"],
                requester_principal_id=ctx.ids["owner"],
                owner_principal_id=ctx.ids["owner"],
                employee_release_id=ctx.ids["release"],
                business_key="budget-" + task_id.hex,
                goal="SQL bookkeeping fixture, never executed",
                risk_level="low",
                input_manifest={},
                input_digest=request_hash,
            )
        )
        session.add(
            ModelBudgetPool(
                profile_key="m3-acceptance-v1",
                tenant_id=ctx.ids["tenant"],
                created_by=ctx.ids["owner"],
            )
        )
        await session.flush()
        session.add_all(accounts)
        session.add_all(
            ActivityOperation(
                tenant_id=ctx.ids["tenant"],
                operation_id=identity,
                task_id=task_id,
                operation_type="model_call",
                target_type="employee_release",
                target_id=ctx.ids["release"],
                request_hash=request_hash,
                state="claimed",
                first_run_id="unexecuted-budget-fixture",
                attempt_count=0,
                external_receipt=None,
            )
            for identity in operations
        )
    actor = ActorContext(
        ctx.ids["owner"],
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        ctx.ids["tenant"],
        uuid4(),
        correlation_id="budget-fixture",
        trace_id="a" * 32,
    )
    grant = BudgetGrant(
        actor,
        tuple(a.id for a in accounts),
        ctx.ids["organization"],
        ctx.ids["workspace"],
        ("synthetic-test-policy:1",),
    )
    admission = Admission(grant)
    ledger = SqlModelBudgetLedger(sessions, admission)
    admission.denied = True
    with pytest.raises(AuthorizationDenied):
        await ledger.reserve(ctx.ids["tenant"], operations[0], request_hash, Decimal("0.4"))
    admission.denied = False
    # The preparation adapter uses this same primitive inside its larger transaction.
    # An error after reserve must roll back the hold and all ledger facts together.
    with pytest.raises(RuntimeError, match="injected preparation failure"):
        async with sessions() as session, session.begin():
            await ledger.reserve_in_session(
                session, ctx.ids["tenant"], operations[0], request_hash, Decimal("0.4")
            )
            raise RuntimeError("injected preparation failure")
    async with sessions() as session:
        assert await session.scalar(select(ModelBudgetReservation)) is None
        balances = tuple((await session.scalars(select(ModelBudgetAccount))).all())
        assert len(balances) == 4 and all(a.held_amount == 0 for a in balances)
    values = await asyncio.gather(
        *(
            ledger.reserve(ctx.ids["tenant"], op, request_hash, Decimal("0.4"))
            for op in operations[:6]
        ),
        return_exceptions=True,
    )
    admitted = [
        op
        for op, result in zip(operations, values, strict=False)
        if not isinstance(result, BaseException)
    ]
    assert len(admitted) == 2 and sum(isinstance(value, BudgetExhausted) for value in values) == 4
    async with sessions() as session:
        rows = tuple((await session.scalars(select(ModelBudgetAccount))).all())
        assert all(row.held_amount == Decimal("0.8") and row.settled_amount == 0 for row in rows)
    original = await ledger.reserve(ctx.ids["tenant"], admitted[0], request_hash, Decimal("0.4"))
    if calculation:
        # Native bookkeeping/quote graph fixture, not supplier access or price proof.
        # Only the admitted operation has real funds and may acquire a preparation.
        pins = []
        async with sessions() as session, session.begin():
            for target_key in ("synthetic-sql-primary", "synthetic-sql-backup"):
                target = {"target_key": target_key}
                access, price = uuid4(), uuid4()
                access_doc = {"target": target, "synthetic_bookkeeping_fixture": True}
                price_doc = {
                    "profile": "gridcrew.model.public-reference-price.v1",
                    "target": target,
                    "access_evidence_checksum": payload_checksum(access_doc),
                    "status": "public_reference_only",
                    "account_price_verified": False,
                    "account_billing_verified": False,
                    "synthetic_bookkeeping_fixture": True,
                }
                for identity, kind, source, doc in (
                    (access, "model_account_access_v1", "synthetic SQL access fixture", access_doc),
                    (
                        price,
                        "model_public_reference_price_v1",
                        "gridcrew.model.public-reference-price.v1",
                        price_doc,
                    ),
                ):
                    session.add(
                        Evidence(
                            id=identity,
                            tenant_id=ctx.ids["tenant"],
                            organization_id=ctx.ids["organization"],
                            workspace_id=ctx.ids["workspace"],
                            source_kind=kind,
                            source=source,
                            checksum=payload_checksum(doc),
                            verification_status="verified",
                            verification_details=doc,
                            schema_version=1,
                            actor_id=ctx.ids["owner"],
                            correlation_id="synthetic-preparation-budget-fixture",
                            trace_id="a" * 32,
                        )
                    )
                pins.append(
                    {
                        "target": target,
                        "access_evidence_id": str(access),
                        "access_evidence_checksum": payload_checksum(access_doc),
                        "price_evidence_id": str(price),
                        "price_evidence_checksum": payload_checksum(price_doc),
                    }
                )
            operation = await session.get(ActivityOperation, (ctx.ids["tenant"], admitted[0]))
            assert operation is not None
            operation.external_receipt = {
                "profile": "gridcrew.model.preparation.v2",
                "tenant_id": str(ctx.ids["tenant"]),
                "task_id": str(task_id),
                "operation_id": str(admitted[0]),
                "request_hash": request_hash,
                "reservation_id": str(original.id),
                "amount_cny": "0.4",
                "quote_pins": pins,
                "messages_checksum": "a" * 64,
                "estimate_profiles": ["gridcrew.model.visible-utf8-estimate.v1"] * 2,
                "estimate_checksums": ["b" * 64, "c" * 64],
            }
            operation.result_digest = payload_checksum(operation.external_receipt)
        with pytest.raises(DBAPIError, match="model preparation is immutable"):
            async with sessions() as session, session.begin():
                operation = await session.get(ActivityOperation, (ctx.ids["tenant"], admitted[0]))
                assert operation is not None
                operation.external_receipt = None
    assert await ledger.mark_sending(ctx.ids["tenant"], admitted[0], request_hash)
    assert not await ledger.mark_sending(ctx.ids["tenant"], admitted[0], request_hash)
    assert (
        await ledger.mark_unknown(ctx.ids["tenant"], admitted[0], request_hash)
    ).state == "pending"
    with pytest.raises(InvalidMutation):
        await ledger.release_unsent(ctx.ids["tenant"], admitted[0], request_hash)
    await ledger.release_unsent(ctx.ids["tenant"], admitted[1], request_hash)
    evidence_ids = tuple(uuid4() for _ in range(4))
    async with sessions() as session, session.begin():
        # Real rows, synthetic fee facts: byte-identical separate verified proofs are not hidden.
        session.add_all(
            Evidence(
                id=identity,
                tenant_id=ctx.ids["tenant"],
                organization_id=ctx.ids["organization"],
                workspace_id=ctx.ids["workspace"],
                source_kind="synthetic_budget_fixture",
                source="unexecuted bookkeeping test",
                checksum="b" * 64,
                verification_status="verified",
                verification_details={"synthetic": True},
                schema_version=1,
                actor_id=ctx.ids["owner"],
                correlation_id="budget-fixture",
                trace_id="a" * 32,
            )
            for identity in evidence_ids
        )
    if calculation:
        # Native counter/trigger test only: prior calculation producer is a trusted double.
        async with sessions() as session, session.begin():
            row = await session.get(ModelBudgetReservation, original.id)
            assert row is not None
            row.state = "settled"
            row.revision += 1
            session.add(
                ModelBudgetSettlement(
                    id=uuid4(),
                    tenant_id=ctx.ids["tenant"],
                    reservation_id=row.id,
                    kind="test_calculation",
                    amount=Decimal("0.05"),
                    evidence_id=evidence_ids[3],
                    proof_hash="b" * 64,
                )
            )
            for a in await session.scalars(select(ModelBudgetAccount)):
                a.held_amount, a.settled_amount = Decimal("0"), Decimal("0.05")
    assert (
        await ledger.record_charge(
            ctx.ids["tenant"], admitted[0], request_hash, evidence_ids[0], Decimal("0.45")
        )
    ).state == "settled"
    assert (
        await ledger.record_charge(
            ctx.ids["tenant"], admitted[0], request_hash, evidence_ids[0], Decimal("0.45")
        )
    ).id == original.id
    await ledger.record_charge(
        ctx.ids["tenant"],
        admitted[0],
        request_hash,
        evidence_ids[1],
        Decimal("0.15"),
        additional=True,
    )
    await ledger.record_charge(
        ctx.ids["tenant"],
        admitted[0],
        request_hash,
        evidence_ids[2],
        Decimal("0.8"),
        additional=True,
    )
    async with sessions() as session:
        rows = tuple((await session.scalars(select(ModelBudgetAccount))).all())
        assert all(row.held_amount == 0 and row.settled_amount == Decimal("1.4") for row in rows)
    with pytest.raises(BudgetExhausted):
        await ledger.reserve(ctx.ids["tenant"], operations[6], request_hash, Decimal("0.000001"))
    with pytest.raises(DBAPIError):
        async with ctx.engine.begin() as connection:
            await connection.execute(text("UPDATE model_budget_accounts SET settled_amount = 0"))
    with pytest.raises(DBAPIError):
        async with ctx.engine.begin() as connection:
            await connection.execute(text("DELETE FROM model_budget_settlements"))
