"""Real PostgreSQL registration/rollback; synthetic IAM, no provider or Worker I/O."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import pytest
from asyncpg import PostgresError  # type: ignore[import-untyped]
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    InvalidMutation,
)
from gridcrew_application.model_calibration import CalibrationNativeVerifier
from gridcrew_application.publication_funding import assess_funding
from gridcrew_contracts.model_calibration import (
    CalibrationNativeContext,
    CalibrationPlan,
    CalibrationProjection,
    CalibrationTaskRequest,
    CalibrationWire,
)
from gridcrew_domain import ActorType
from gridcrew_model_gateway.calibration import encode_calibration_payload, observe_calibration
from gridcrew_persistence.model_budget import BudgetGrant, SqlModelBudgetLedger
from gridcrew_persistence.model_budget_models import ModelBudgetAccount, ModelBudgetPool
from gridcrew_persistence.model_calibration import SqlCalibrationStore, budget_operation_id
from gridcrew_persistence.model_observations import ObservationBlobs
from gridcrew_persistence.models import ActivityOperation, Principal, Task
from gridcrew_persistence.publication_funding import SqlPublicationFundingReader
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from tests.fixtures.m3_calibration import plan, probe
from tests.integration.test_m2_task_delivery import _seed_task_source
from tests.integration.test_m3_model_budget import Admission, isolated_budget_database  # noqa: F401
from tests.integration.test_m3_registry_migrations import (
    M3_HEAD,
    migrate,
    owned_runtime_url,
    owned_url,
)
from tests.test_m3_calibration_admission import Authorization, authority

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_budget_database")]


class NoExternalIO:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError("SQL registration must not invoke native/blob/provider I/O")


@asynccontextmanager
async def fixture(
    revision: str = M3_HEAD,
    *,
    new_primary: bool = False,
    all_openai: bool = False,
    openai_fallback: str = "openai.global.sol61.v1",
    calibration_plan_override: CalibrationPlan | None = None,
) -> AsyncIterator[tuple[AsyncEngine, SqlCalibrationStore, CalibrationPlan, Authorization]]:
    url = owned_url()
    await asyncio.to_thread(migrate, url, revision)
    engine = create_async_engine(url)
    try:
        ids, _ = await _seed_task_source(engine)
        initial = plan(primary="qwen3.8-flash" if new_primary else "qwen3.7-flash-2026-07-15")
        if all_openai:
            from tests.test_m3_openai_pair import calibration_plan

            initial = calibration_plan(openai_fallback)
        if calibration_plan_override is not None:
            initial = calibration_plan_override
        p = CalibrationPlan.model_validate(
            initial.model_copy(
                update={
                    "tenant_id": ids["tenant"],
                    "organization_id": ids["organization"],
                    "workspace_id": ids["workspace"],
                    "requester_principal_id": ids["owner"],
                    "tasks": tuple(
                        entry.model_copy(update={"employee_release_id": ids["release"]})
                        for entry in initial.tasks
                    ),
                }
            ).model_dump()
        )
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as session, session.begin():
            session.add_all(
                Principal(
                    id=identity,
                    actor_type="service",
                    status="active",
                    display_name="Synthetic calibration collector",
                    version=1,
                )
                for identity in (p.executor_principal_id, p.collector_principal_id)
            )
            await session.flush()
            session.add(
                ModelBudgetPool(
                    tenant_id=p.tenant_id,
                    profile_key="m3-acceptance-v1",
                    created_by=p.requester_principal_id,
                )
            )
        auth = Authorization()
        store = SqlCalibrationStore(
            sessions,
            authority(p, auth),
            cast(CalibrationNativeVerifier, NoExternalIO()),
            cast(ObservationBlobs, NoExternalIO()),
            encode_calibration_payload,
            observe_calibration,
        )
        yield engine, store, p, auth
    finally:
        await engine.dispose()


async def counts(engine: AsyncEngine) -> dict[str, int]:
    names = (
        "model_calibration_runs",
        "model_calibration_tasks",
        "tasks",
        "activity_operations",
        "temporal_dispatch_records",
        "model_budget_accounts",
        "model_budget_reservations",
        "model_budget_task_bindings",
        "model_budget_reservation_accounts",
        "audit_events",
        "outbox_events",
    )
    async with engine.connect() as conn:
        return {
            name: int(await conn.scalar(text("SELECT count(*) FROM " + name)) or 0)  # noqa: S608
            for name in names
        }


async def test_shared_funding_retains_original_calibration_holds_without_mutation() -> None:
    async with fixture() as (engine, store, p, _):
        await store.register_plan(p)
        before = await counts(engine)
        runtime = create_async_engine(owned_runtime_url())
        try:
            for calculation in (False, True):
                reader = SqlPublicationFundingReader.from_engine(
                    runtime, test_costs_enabled=calculation
                )
                value = await reader.read(p.tenant_id)
                assert value is not None
                assert value.reservation_count == value.unresolved_reservations == 2
                assert value.invalid_reservations == 0
                assert assess_funding(value, test_costs_enabled=calculation) == (
                    ("passed", ())
                    if calculation
                    else ("unknown", ("funding_reservations_unresolved",))
                )
                assert all(a.held == a.recomputed_held == Decimal("2") for a in value.accounts)
                assert all(
                    a.settled == a.recomputed_settled == Decimal("0") for a in value.accounts
                )
        finally:
            await runtime.dispose()
        assert await counts(engine) == before


@pytest.mark.parametrize("fallback", ["openai.global.sol61.v1", "openai.global.terra61.v1"])
async def test_all_openai_pair_requires_the_upgrade_and_preserves_history_on_downgrade(
    fallback: str,
) -> None:
    async with fixture(
        "0097_m3_approval_prompt_suite", all_openai=True, openai_fallback=fallback
    ) as (engine, store, p, _):
        before = await counts(engine)
        with pytest.raises(DBAPIError, match="ck_calibration_target"):
            await store.register_plan(p)
        assert await counts(engine) == before
        await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
        await store.register_plan(p)
        registered = await counts(engine)
        assert registered["model_calibration_tasks"] - before["model_calibration_tasks"] == 2
        async with engine.connect() as connection:
            keys = (
                (
                    await connection.execute(
                        text("SELECT target_key FROM model_calibration_tasks ORDER BY target_key")
                    )
                )
                .scalars()
                .all()
            )
            assert keys == sorted(("openai.global.luna6.v1", fallback))
            assert await connection.scalar(
                text("SELECT held_amount FROM model_budget_accounts WHERE kind='total'")
            ) == Decimal("2")
        with pytest.raises(
            (DBAPIError, PostgresError), match="OpenAI pair history prevents destructive downgrade"
        ) as rejected:
            await asyncio.to_thread(_downgrade, owned_url(), "0097_m3_approval_prompt_suite")
        assert getattr(rejected.value, "sqlstate", None) == "23514"
        assert await counts(engine) == registered


async def test_new_primary_upgrade_registers_shared_budget_without_rewriting_old_schema() -> None:
    async with fixture("0063_m3_guided_prompt_suite", new_primary=True) as (engine, store, p, _):
        before = await counts(engine)
        with pytest.raises(DBAPIError, match="ck_calibration_target"):
            await store.register_plan(p)
        assert await counts(engine) == before
        await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
        await store.register_plan(p)
        after = await counts(engine)
        assert after["model_calibration_runs"] - before["model_calibration_runs"] == 1
        assert after["model_calibration_tasks"] - before["model_calibration_tasks"] == 2
        async with engine.connect() as connection:
            rows = (
                (
                    await connection.execute(
                        text("SELECT target_key FROM model_calibration_tasks ORDER BY target_key")
                    )
                )
                .scalars()
                .all()
            )
            assert rows == ["ark.cn.lite.260915", "bailian.cn.qwen38flash.v1"]
            assert await connection.scalar(
                text("SELECT held_amount FROM model_budget_accounts WHERE kind='total'")
            ) == Decimal("2")
            assert await connection.scalar(
                text("SELECT settled_amount FROM model_budget_accounts WHERE kind='total'")
            ) == Decimal("0")


@pytest.mark.parametrize("change", ["reference", "model", "price"])
async def test_tampered_primary_plan_is_rejected_before_database_writes(
    change: str,
) -> None:
    async with fixture(new_primary=True) as (engine, store, p, _):
        if change == "reference":
            from gridcrew_contracts.model_calibration import CALIBRATION_REFERENCE_PRICE_SHA256

            bad = p.model_copy(
                update={"reference_price_checksum": CALIBRATION_REFERENCE_PRICE_SHA256}
            )
        else:
            target = p.tasks[0].target.model_copy(
                update={"model" if change == "model" else "price_version": "wrong-reference"}
            )
            bad = p.model_copy(
                update={"tasks": (p.tasks[0].model_copy(update={"target": target}), p.tasks[1])}
            )
        before = await counts(engine)
        # The changed immutable plan also changes its checksum. The original
        # explicit run grant must reject it before entering the SQL transaction.
        with pytest.raises(
            ValueError, match=r"calibration\.explicit_current_run_enablement_required"
        ):
            await store.register_plan(bad)
        assert await counts(engine) == before


async def test_original_0052_reproduces_failure_and_0053_registers_two_tasks_atomically() -> None:
    async with fixture("0052_m3_model_calibration") as (engine, store, p, _):
        before = await counts(engine)
        with pytest.raises(DBAPIError, match="budget graph, counters or receipt history differs"):
            await store.register_plan(p)
        assert await counts(engine) == before
        await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
        await store.register_plan(p)
        after = await counts(engine)
        expected = {
            "model_calibration_runs": 1,
            "model_calibration_tasks": 2,
            "tasks": 2,
            "activity_operations": 2,
            "temporal_dispatch_records": 2,
            "model_budget_accounts": 5,
            "model_budget_reservations": 2,
            "model_budget_task_bindings": 2,
            "model_budget_reservation_accounts": 8,
            "audit_events": 4,
            "outbox_events": 4,
        }
        assert {key: after[key] - before[key] for key in after} == expected
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text("SELECT kind,held_amount,settled_amount FROM model_budget_accounts")
                )
            ).all()
            assert sorted((r.kind, r.held_amount, r.settled_amount) for r in rows) == [
                ("daily", Decimal("2"), Decimal("0")),
                ("round", Decimal("2"), Decimal("0")),
                ("task", Decimal("1"), Decimal("0")),
                ("task", Decimal("1"), Decimal("0")),
                ("total", Decimal("2"), Decimal("0")),
            ]
        await store.register_plan(p)
        assert await counts(engine) == after
        with pytest.raises(
            (DBAPIError, PostgresError), match="calibration budget history prevents downgrade"
        ):
            await asyncio.to_thread(_downgrade, owned_url())


def _downgrade(url: str, target: str = "0052_m3_model_calibration") -> None:
    from alembic import command
    from alembic.config import Config

    from tests.integration.test_m3_registry_migrations import ROOT

    config = Config(ROOT / "migrations/alembic.ini")
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    # env.py reads GRIDCREW_DATABASE_URL, as does the existing migrate helper.
    import os

    previous = os.environ.get("GRIDCREW_DATABASE_URL")
    os.environ["GRIDCREW_DATABASE_URL"] = url
    try:
        command.downgrade(config, target)
    finally:
        if previous is None:
            os.environ.pop("GRIDCREW_DATABASE_URL", None)
        else:
            os.environ["GRIDCREW_DATABASE_URL"] = previous


async def test_second_task_admission_failure_rolls_back_first_task_and_all_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with fixture() as (engine, store, p, _):
        before = await counts(engine)
        original = store.admission.verify_operation

        async def refuse_second(session: Any, operation: Any) -> Any:
            if operation.task_id == p.tasks[1].task_id:
                raise AuthorizationDenied("second Task revoked")
            return await original(session, operation)

        monkeypatch.setattr(store.admission, "verify_operation", refuse_second)
        with pytest.raises(AuthorizationDenied, match="second Task revoked"):
            await store.register_plan(p)
        assert await counts(engine) == before


@pytest.mark.parametrize(
    "change",
    [
        "target_type='employee_release'",
        "target_id=gen_random_uuid()",
        "operation_type='unregistered_operation'",
        "request_hash=repeat('0',64)",
    ],
)
async def test_calibration_operation_cannot_change_its_purpose_or_original(change: str) -> None:
    async with fixture() as (engine, store, p, _):
        await store.register_plan(p)
        before = await counts(engine)
        with pytest.raises(DBAPIError, match="budget graph, counters or receipt history differs"):
            async with engine.begin() as conn:
                await conn.execute(
                    text("UPDATE activity_operations SET " + change + " WHERE operation_id=:id"),  # noqa: S608
                    {"id": budget_operation_id(p, p.tasks[0].task_id)},
                )
        assert await counts(engine) == before


async def test_calibration_hold_cannot_change_shared_counter() -> None:
    async with fixture() as (engine, store, p, _):
        await store.register_plan(p)
        with pytest.raises(DBAPIError, match="budget graph, counters or receipt history differs"):
            async with engine.begin() as conn:
                await conn.execute(
                    text("UPDATE model_budget_accounts SET held_amount=0 WHERE kind='total'")
                )


async def test_bare_calibration_operation_cannot_borrow_a_normal_task_budget() -> None:
    async with fixture() as (engine, _store, p, _):
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        task_id, operation_id = p.tasks[0].task_id, uuid4()
        accounts = tuple(
            ModelBudgetAccount(
                id=uuid4(),
                tenant_id=p.tenant_id,
                profile_key="m3-acceptance-v1",
                kind=kind,
                bucket_key="total" if kind == "total" else "synthetic:" + kind,
                limit_amount=Decimal(cap),
                held_amount=Decimal("0"),
                settled_amount=Decimal("0"),
            )
            for kind, cap in (("total", "500"), ("daily", "100"), ("round", "2"), ("task", "1"))
        )
        async with sessions() as session, session.begin():
            session.add(
                Task(
                    id=task_id,
                    tenant_id=p.tenant_id,
                    organization_id=p.organization_id,
                    workspace_id=p.workspace_id,
                    requester_principal_id=p.requester_principal_id,
                    owner_principal_id=p.requester_principal_id,
                    employee_release_id=p.tasks[0].employee_release_id,
                    business_key="bare-calibration",
                    goal="Never run",
                    risk_level="low",
                    input_manifest={},
                    input_digest=p.checksum,
                )
            )
            await session.flush()
            session.add_all(accounts)
            session.add(
                ActivityOperation(
                    tenant_id=p.tenant_id,
                    operation_id=operation_id,
                    task_id=task_id,
                    operation_type="model_calibration",
                    target_type="task",
                    target_id=task_id,
                    request_hash=p.checksum,
                    state="claimed",
                    first_run_id="",
                    attempt_count=0,
                )
            )
        context = ActorContext(
            p.requester_principal_id,
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            p.tenant_id,
            uuid4(),
            correlation_id="synthetic",
            trace_id="synthetic",
        )
        grant = BudgetGrant(
            context,
            tuple(a.id for a in accounts),
            p.organization_id,
            p.workspace_id,
            ("synthetic",),
        )
        ledger = SqlModelBudgetLedger(sessions, Admission(grant))
        before = await counts(engine)
        with pytest.raises(DBAPIError, match="budget graph, counters or receipt history differs"):
            await ledger.reserve(p.tenant_id, operation_id, p.checksum, Decimal("1"))
        assert await counts(engine) == before


async def test_registration_projection_input_send_and_first_receipt_keep_unknown_hold() -> None:
    from tests.test_m3_calibration_receipts import Blobs

    async with fixture() as (engine, store, p, _):
        await store.register_plan(p)
        request = CalibrationTaskRequest(plan=p, task=p.tasks[0])
        native = CalibrationNativeContext(
            "synthetic-db", "synthetic-calibration-child", str(uuid4()), str(uuid4())
        )

        class Native:
            async def verify(self, request: object, probe: object) -> CalibrationNativeContext:
                return native

        store.native = cast(CalibrationNativeVerifier, Native())
        store.blobs = cast(ObservationBlobs, Blobs())
        await store.project(CalibrationProjection(request=request, state="started"))
        test_probe = probe(p)
        payload = encode_calibration_payload(p, test_probe)
        input_id = await store.stage_input(request, test_probe, payload)
        sent = await store.begin_send(request, test_probe, payload, input_id)
        assert sent is not None
        assert await store.begin_send(request, test_probe, payload, input_id) is None
        body = json.dumps(
            {
                "id": "synthetic-request",
                "object": "chat.completion",
                "model": p.tasks[0].target.model,
                "usage": {"prompt_tokens": 31, "completion_tokens": 5, "total_tokens": 36},
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "ok"},
                    }
                ],
            }
        ).encode()
        wire = CalibrationWire(
            datetime.now(UTC), body, http_status=200, provider_request_id="synthetic-request"
        )
        observation = await store.record(request, sent, wire)
        assert observation.stop_reason == "framing_unverified"
        assert observation.actual_cost_status == "unknown"
        assert await store.record(request, sent, wire) == observation
        await store.project(CalibrationProjection(request=request, state="failed"))
        before = await counts(engine)
        facts = await SqlPublicationFundingReader.from_engine(engine).read(p.tenant_id)
        assert facts is not None and facts.invalid_reservations == 0
        assert facts.reservation_count == facts.unresolved_reservations == 2
        assert assess_funding(facts) == ("unknown", ("funding_reservations_unresolved",))
        assert await counts(engine) == before
        with pytest.raises(InvalidMutation, match="already_stopped"):
            await store.stage_input(
                request, probe(p, number=2), encode_calibration_payload(p, probe(p, number=2))
            )
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT count(*) FROM model_calibration_sends")) == 1
            assert await conn.scalar(text("SELECT count(*) FROM model_calibration_receipts")) == 1
            assert await conn.scalar(text("SELECT count(*) FROM model_budget_settlements")) == 0
            assert (
                await conn.scalar(
                    text(
                        "SELECT count(*) FROM model_budget_reservations "
                        "WHERE state='pending' AND sent_at IS NOT NULL"
                    )
                )
                == 1
            )
            assert await conn.scalar(
                text("SELECT held_amount FROM model_budget_accounts WHERE kind='total'")
            ) == Decimal("2")


@pytest.mark.parametrize(
    "mode",
    [
        "known",
        "host_clock_ahead",
        "stop_before_receipt",
        "future_stop",
        "unknown",
        "missing_usage",
        "model_mismatch",
        "bad_raw",
        "revoked_collector",
    ],
)
async def test_known_fenced_calibration_uses_original_ledger_without_rewriting_sources(
    mode: str,
) -> None:
    """Real SQL amounts/idempotency/rejection; native/blob/IAM/provider ports are synthetic."""
    from gridcrew_contracts.model_calibration import calibration_workflow_id
    from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
    from gridcrew_persistence.calibration_test_costs import SqlCalibrationTestCosts

    from tests.test_m3_calibration_receipts import Blobs

    async with fixture() as (engine, store, p, auth):
        await store.register_plan(p)
        request = CalibrationTaskRequest(plan=p, task=p.tasks[0])
        parent = calibration_workflow_id(p.tenant_id, p.run_id)
        native = CalibrationNativeContext(
            "synthetic-db", f"{parent}-{p.tasks[0].task_id.hex}", str(uuid4()), parent
        )

        class Native:
            async def verify(self, request: object, probe: object) -> CalibrationNativeContext:
                return native

        blobs = Blobs()
        store.native = Native()
        store.blobs = blobs
        await store.project(CalibrationProjection(request=request, state="started"))
        test_probe = probe(p)
        payload = encode_calibration_payload(p, test_probe)
        input_id = await store.stage_input(request, test_probe, payload)
        sent = await store.begin_send(request, test_probe, payload, input_id)
        assert sent is not None
        if mode in {"stop_before_receipt", "future_stop"}:
            from gridcrew_persistence.model_calibration_models import ModelCalibrationStop

            async with store.sessions() as session, session.begin():
                session.add(
                    ModelCalibrationStop(
                        tenant_id=p.tenant_id,
                        run_id=p.run_id,
                        reason="framing_unverified",
                        created_at=(
                            sent.sent_at + timedelta(days=1)
                            if mode == "future_stop"
                            else sent.sent_at - timedelta(seconds=1)
                        ),
                    )
                )
        body: dict[str, object] = {
            "id": "synthetic-calculation",
            "object": "chat.completion",
            "model": "wrong-model" if mode == "model_mismatch" else p.tasks[0].target.model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "ok"},
                }
            ],
        }
        if mode != "missing_usage":
            body["usage"] = {"prompt_tokens": 31, "completion_tokens": 5, "total_tokens": 36}
        observed_at = datetime.now(UTC)
        if mode == "host_clock_ahead":
            # A valid host timestamp need not precede the database clock. Keep
            # the source bytes/time intact and require native receipt ordering.
            observed_at += timedelta(seconds=1)
        wire = (
            CalibrationWire(datetime.now(UTC), b"", transport_error="timeout")
            if mode == "unknown"
            else CalibrationWire(
                observed_at, json.dumps(body).encode(), 200, "synthetic-calculation"
            )
        )
        observation = await store.record(request, sent, wire)
        if mode == "bad_raw":
            key = next(k for k in blobs.values if "/output/" in k)
            blobs.values[key] = b"changed"
        if mode == "revoked_collector":
            auth.denied.add(p.collector_principal_id)
        calculator = SqlCalibrationTestCosts(
            store.authority,
            blobs,
            encode_calibration_payload,
            observe_calibration,
            FrozenPublicModelPrices(),
            enabled=True,
        )
        ledger = SqlModelBudgetLedger(store.sessions, store.admission, test_costs=calculator)
        operation = budget_operation_id(p, p.tasks[0].task_id)

        async def originals() -> dict[str, object]:
            async with engine.connect() as conn:
                return {
                    table: (
                        await conn.execute(
                            text("SELECT row_to_json(t) FROM " + table + " t ORDER BY 1::text")  # noqa: S608 -- fixed local table tuple
                        )
                    )
                    .scalars()
                    .all()
                    for table in (
                        "model_calibration_runs",
                        "model_calibration_sends",
                        "model_calibration_receipts",
                        "model_calibration_stops",
                    )
                }

        before = await originals()
        if mode not in {"known", "host_clock_ahead"}:
            with pytest.raises((InvalidMutation, AuthorizationDenied)) as rejected:
                await ledger.record_test_cost(p.tenant_id, operation, p.checksum)
            if mode == "future_stop":
                assert (
                    str(rejected.value)
                    == "calibration.test_calculation_immutable_send_fence_required"
                )
            assert await originals() == before
            async with engine.connect() as conn:
                assert await conn.scalar(text("SELECT count(*) FROM model_budget_settlements")) == 0
                assert await conn.scalar(
                    text("SELECT held_amount FROM model_budget_accounts WHERE kind='total'")
                ) == Decimal("2")
            return
        # Revoking the requester does not prevent capturing an already paid known reply.
        auth.denied.add(p.requester_principal_id)
        result = await ledger.record_test_cost(p.tenant_id, operation, p.checksum)
        assert result.state == "settled"
        assert await ledger.record_test_cost(p.tenant_id, operation, p.checksum) == result
        assert await store.record(request, sent, wire) == observation
        assert await originals() == before
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT kind,held_amount,settled_amount "
                        "FROM model_budget_accounts ORDER BY kind"
                    )
                )
            ).all()
            amount = Decimal(
                "0.00001020"
            )  # 31 * 0.20/M + 5 * 0.80/M, frozen original Flash prices.
            assert [
                (r.kind, r.held_amount, r.settled_amount) for r in rows if r.kind != "task"
            ] == [
                ("daily", Decimal("1"), amount),
                ("round", Decimal("1"), amount),
                ("total", Decimal("1"), amount),
            ]
            assert (
                await conn.scalar(
                    text(
                        "SELECT count(*) FROM model_budget_settlements "
                        "WHERE kind='test_calculation'"
                    )
                )
                == 1
            )
            assert await conn.scalar(text("SELECT count(*) FROM model_calibration_sends")) == 1
        with pytest.raises(InvalidMutation, match="already_stopped"):
            second = probe(p, number=2)
            await store.stage_input(request, second, encode_calibration_payload(p, second))
        facts = await SqlPublicationFundingReader.from_engine(engine, test_costs_enabled=True).read(
            p.tenant_id
        )
        assert facts is not None and facts.invalid_reservations == 0


async def test_calibration_executions_remain_owned_by_their_separate_native_reader() -> None:
    """Actual SQL selection; these native contexts are explicit doubles, not executions."""
    from gridcrew_persistence import SqlTaskCommandStore, SqlTemporalDispatchStore
    from gridcrew_persistence.evaluation_dispatch_scope import EvaluationDispatchScope
    from gridcrew_persistence.evaluation_workflow import SqlEvaluationWorkflowIntents
    from gridcrew_persistence.observation import SqlExecutionObservationReader

    async with fixture() as (engine, store, p, _):
        await store.register_plan(p)
        namespace = "calibration-selection-" + uuid4().hex

        class Native:
            async def verify(
                self, request: CalibrationTaskRequest, probe: object
            ) -> CalibrationNativeContext:
                return CalibrationNativeContext(
                    namespace,
                    "synthetic-calibration-" + request.task.task_id.hex,
                    str(uuid4()),
                    str(uuid4()),
                )

        store.native = cast(CalibrationNativeVerifier, Native())
        for task in p.tasks:
            await store.project(
                CalibrationProjection(
                    request=CalibrationTaskRequest(plan=p, task=task), state="started"
                )
            )
        runtime = create_async_engine(owned_runtime_url())
        try:
            selected = await SqlTemporalDispatchStore.from_engine(runtime).open_executions(
                limit=2048
            )
            assert not {t.task_id for t in p.tasks} & {e.task_id for e in selected}
            observed = await SqlExecutionObservationReader(runtime).read(namespace)
            assert observed.runs == () and observed.runs_complete
            assert any(d.kind == "calibration" and d.count == 2 for d in observed.dispatch)
            # Real application-role SQL: an absent selected evaluation cannot
            # lease work from another owner or fall back to the global queue.
            before = await counts(engine)
            selection_scope = EvaluationDispatchScope(p.tenant_id, uuid4())
            scoped_tasks = SqlTemporalDispatchStore.from_engine(
                runtime, evaluation_scope=selection_scope
            )
            assert (
                await scoped_tasks.claim_starts(
                    worker_id="absent-evaluation",
                    now=datetime.now(UTC),
                    lease_duration=timedelta(seconds=30),
                    batch_size=20,
                )
                == ()
            )
            assert await scoped_tasks.open_executions(limit=20) == ()
            assert (
                await SqlTaskCommandStore.from_engine(
                    runtime, evaluation_scope=selection_scope
                ).claim_updates(
                    worker_id="absent-evaluation",
                    now=datetime.now(UTC),
                    lease_duration=timedelta(seconds=30),
                    batch_size=20,
                )
                == ()
            )
            assert (
                await SqlEvaluationWorkflowIntents.from_engine(
                    runtime, evaluation_scope=selection_scope
                ).claim(
                    "absent-evaluation",
                    datetime.now(UTC),
                    timedelta(seconds=30),
                    20,
                )
                == ()
            )
            assert await counts(engine) == before
            async with engine.connect() as c:
                assert await c.scalar(text("SELECT count(*) FROM workflow_execution_runs")) == 2
                assert (
                    await c.scalar(
                        text(
                            "SELECT count(*) FROM workflow_execution_runs WHERE "
                            "last_reconcile_attempt_at IS NOT NULL OR close_status IS NOT NULL"
                        )
                    )
                    == 0
                )
                assert await c.scalar(
                    text("SELECT held_amount FROM model_budget_accounts WHERE kind='total'")
                ) == Decimal("2")
        finally:
            await runtime.dispose()
