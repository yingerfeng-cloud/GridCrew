"""Actual ledger/verifier/OTel; SQL transactions, account source, IAM and blobs are doubles."""

import hashlib
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.model_budget_observation import ModelBudgetObservation
from gridcrew_domain.model_budget import CEILINGS, BudgetExhausted
from gridcrew_observability.model_budget import ModelBudgetTelemetry
from gridcrew_observability.prometheus import parse_gridcrew_metrics
from gridcrew_observability.runtime import create_noop_observability
from gridcrew_persistence.model_budget import BudgetAdmission, SqlModelBudgetLedger
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetReservation,
    ModelBudgetReservationAccount,
    ModelBudgetSettlement,
)
from gridcrew_persistence.model_preparation import SqlModelCallPreparer
from gridcrew_persistence.models import OutboxEvent
from gridcrew_worker_agent import factory, main
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_budget_observation import BudgetTelemetryProbe, budget_telemetry
from tests.fixtures.m3_cognitive_composition import closed_bindings
from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture
from tests.fixtures.m3_model_charges import ChargeFixture, attach_statement, charge_fixture

REFUSED = "gridcrew.model.budget.refusals"
SETTLED = "gridcrew.model.budget.settlements"
CONFIRMED = "gridcrew.model.confirmed.cost"


@pytest.fixture
def probe() -> Iterator[BudgetTelemetryProbe]:
    with budget_telemetry() as value:
        yield value


def observe_charge(f: ChargeFixture, observation: ModelBudgetObservation) -> None:
    f.ledger = SqlModelBudgetLedger(
        cast(async_sessionmaker[AsyncSession], f.sql),
        f.ledger._admission,
        observation=observation,
    )


async def reservation_ledger(
    f: ChargeFixture, observation: ModelBudgetObservation
) -> SqlModelBudgetLedger:
    grant = await f.verify()
    f.sql.rows[ModelBudgetReservation] = []
    f.sql.rows[ModelBudgetReservationAccount] = []
    for account in f.sql.rows[ModelBudgetAccount]:
        account.limit_amount = CEILINGS[account.kind]
        account.held_amount = account.settled_amount = Decimal(0)
    # Reservation authority is an explicit port here. The real ledger still
    # checks operation/hash/Task/scope, locks and every actual account balance.
    admission = Mock(verify_operation=AsyncMock(return_value=grant))
    return SqlModelBudgetLedger(
        cast(async_sessionmaker[AsyncSession], f.sql),
        cast(BudgetAdmission, admission),
        observation=observation,
    )


@pytest.mark.parametrize("dimension", ["total", "daily", "round", "task"])
async def test_authorized_exhaustion_observes_one_dimension_without_changing_any_funds(
    monkeypatch: pytest.MonkeyPatch, probe: BudgetTelemetryProbe, dimension: str
) -> None:
    f = await charge_fixture(monkeypatch)
    ledger = await reservation_ledger(f, probe.observation)
    accounts = f.sql.rows[ModelBudgetAccount]
    exhausted = next(account for account in accounts if account.kind == dimension)
    exhausted.held_amount = exhausted.limit_amount
    before = {a.id: (a.held_amount, a.settled_amount) for a in accounts}
    with pytest.raises(BudgetExhausted):
        await ledger.reserve(
            f.doc.scope.tenant_id, f.doc.operation_id, f.doc.request_hash, Decimal("0.1")
        )
    assert not f.sql.rows[ModelBudgetReservation]
    assert {
        a.id: (a.held_amount, a.settled_amount) for a in f.sql.rows[ModelBudgetAccount]
    } == before
    points = probe.points()
    assert probe.total(REFUSED) == 1 and SETTLED not in points and CONFIRMED not in points
    assert dict(points[REFUSED][0].attributes or {}) == {"account_kind": dimension}
    span = probe.exporter.get_finished_spans()[0]
    assert span.name == "gridcrew.model.budget.refused"
    assert dict(span.attributes or {}) == {"gridcrew.model.budget.account_kind": dimension}


@pytest.mark.parametrize("mode", ["permission", "scope", "invalid_amount"])
async def test_authority_and_validation_errors_are_not_budget_exhaustion_metrics(
    monkeypatch: pytest.MonkeyPatch, probe: BudgetTelemetryProbe, mode: str
) -> None:
    f = await charge_fixture(monkeypatch)
    ledger = await reservation_ledger(f, probe.observation)
    admission = cast(Any, ledger._admission)
    amount = Decimal("0.1")
    expected: type[Exception] = InvalidMutation
    if mode == "permission":
        admission.verify_operation.side_effect = AuthorizationDenied("synthetic private permission")
        expected = AuthorizationDenied
    elif mode == "scope":
        grant = admission.verify_operation.return_value
        admission.verify_operation.return_value = replace(grant, workspace_id=None)
    else:
        amount, expected = Decimal("-1"), ValueError
    with pytest.raises(expected):
        await ledger.reserve(f.doc.scope.tenant_id, f.doc.operation_id, f.doc.request_hash, amount)
    assert not probe.points() and not probe.exporter.get_finished_spans()
    assert not f.sql.rows[ModelBudgetReservation]


async def test_reserved_sent_unknown_and_unsent_release_do_not_invent_actual_cost(
    monkeypatch: pytest.MonkeyPatch, probe: BudgetTelemetryProbe
) -> None:
    f = await charge_fixture(monkeypatch)
    ledger = await reservation_ledger(f, probe.observation)
    args = f.doc.scope.tenant_id, f.doc.operation_id, f.doc.request_hash
    first = await ledger.reserve(*args, Decimal("0.1"))
    assert await ledger.reserve(*args, Decimal("0.1")) == first
    assert (await ledger.release_unsent(*args)).state == "released"
    assert not probe.points()
    # A separate real fixture represents a sent unresolved reservation.
    f = await charge_fixture(monkeypatch)
    ledger = await reservation_ledger(f, probe.observation)
    args = f.doc.scope.tenant_id, f.doc.operation_id, f.doc.request_hash
    await ledger.reserve(*args, Decimal("0.1"))
    assert await ledger.mark_sending(*args)
    assert (await ledger.mark_unknown(*args)).state == "pending"
    assert not probe.points() and not probe.exporter.get_finished_spans()


@pytest.mark.parametrize("amount", [Decimal("0"), Decimal("0.00000001"), Decimal("0.01")])
async def test_confirmed_charge_is_observed_once_after_commit_and_not_once_per_account(
    monkeypatch: pytest.MonkeyPatch, probe: BudgetTelemetryProbe, amount: Decimal
) -> None:
    f = await charge_fixture(monkeypatch)
    statement = f.statement.model_copy(
        update={"entries": (f.statement.entries[0].model_copy(update={"amount_cny": amount}),)}
    )
    f.doc, f.evidence = await attach_statement(f.base, f.sql, statement, kind="primary")
    committed = False
    begin = f.sql.begin

    @asynccontextmanager
    async def commit_boundary() -> AsyncIterator[None]:
        nonlocal committed
        async with begin():
            yield
        committed = True

    monkeypatch.setattr(f.sql, "begin", commit_boundary)
    settled = probe.observation.settled

    def after_commit(kind: Any, value: Decimal) -> None:
        assert committed
        settled(kind, value)

    monkeypatch.setattr(probe.observation, "settled", after_commit)
    observe_charge(f, probe.observation)
    first = await f.settle()
    assert first.state == "settled" and await f.settle() == first
    assert len(f.sql.rows[ModelBudgetSettlement]) == 1
    assert len(f.sql.rows[ModelBudgetAccount]) == 4
    assert probe.total(SETTLED) == 1
    assert probe.total(CONFIRMED) == pytest.approx(float(amount))
    assert dict(probe.points()[CONFIRMED][0].attributes or {}) == {
        "settlement_kind": "primary",
        "currency": "CNY",
    }
    assert f.sql.rows[ModelBudgetSettlement][0].amount == amount
    assert len(probe.exporter.get_finished_spans()) == 1
    original_cost = f.sql.inner.receipts[-1].body["cost"]
    assert isinstance(original_cost, dict) and original_cost["status"] == "unknown"


async def test_verified_additional_overrun_is_counted_once_and_retains_exact_ledger_amount(
    monkeypatch: pytest.MonkeyPatch, probe: BudgetTelemetryProbe
) -> None:
    f = await charge_fixture(monkeypatch)
    observe_charge(f, probe.observation)
    await f.settle()
    entry = f.statement.entries[0].model_copy(
        update={
            "entry_key": hashlib.sha256(b"synthetic-additional-observed-entry").hexdigest(),
            "amount_cny": Decimal("1.2"),
        }
    )
    f.doc, f.evidence = await attach_statement(
        f.base, f.sql, f.statement.model_copy(update={"entries": (entry,)}), kind="additional"
    )
    await f.settle(additional=True)
    await f.settle(additional=True)
    assert probe.total(SETTLED) == 2 and probe.total(CONFIRMED) == pytest.approx(1.21)
    assert {dict(p.attributes or {})["settlement_kind"] for p in probe.points()[SETTLED]} == {
        "primary",
        "additional",
    }
    assert all(
        a.settled_amount == Decimal("1.21") and a.held_amount == 0
        for a in f.sql.rows[ModelBudgetAccount]
    )


@pytest.mark.parametrize("mode", ["evidence", "outbox", "commit"])
async def test_rejected_source_or_rolled_back_transaction_does_not_report_a_settlement(
    monkeypatch: pytest.MonkeyPatch, probe: BudgetTelemetryProbe, mode: str
) -> None:
    f = await charge_fixture(monkeypatch)
    observe_charge(f, probe.observation)
    expected: type[Exception] = RuntimeError
    if mode == "evidence":
        f.evidence.verification_status = "unverified"
        expected = InvalidMutation
    elif mode == "outbox":
        f.sql.fail_on = OutboxEvent
    else:
        begin = f.sql.begin

        @asynccontextmanager
        async def failed_commit() -> AsyncIterator[None]:
            async with begin():
                yield
                raise RuntimeError("synthetic commit rejected")

        monkeypatch.setattr(f.sql, "begin", failed_commit)
    with pytest.raises(expected):
        await f.settle()
    assert not f.sql.rows.get(ModelBudgetSettlement)
    assert not probe.points() and not probe.exporter.get_finished_spans()


async def test_uncertain_commit_keeps_a_diagnostic_gap_instead_of_recounting_a_durable_charge(
    monkeypatch: pytest.MonkeyPatch, probe: BudgetTelemetryProbe
) -> None:
    f = await charge_fixture(monkeypatch)
    observe_charge(f, probe.observation)
    begin = f.sql.begin

    @asynccontextmanager
    async def lost_commit_response() -> AsyncIterator[None]:
        async with begin():
            yield
        raise RuntimeError("synthetic commit response unavailable")

    monkeypatch.setattr(f.sql, "begin", lost_commit_response)
    with pytest.raises(RuntimeError):
        await f.settle()
    assert len(f.sql.rows[ModelBudgetSettlement]) == 1
    monkeypatch.setattr(f.sql, "begin", begin)
    assert (await f.settle()).state == "settled"
    assert CONFIRMED not in probe.points()  # absence is not confirmed zero cost
    assert len(f.sql.rows[ModelBudgetSettlement]) == 1


@pytest.mark.parametrize("phase", ["refusal", "settlement"])
async def test_an_observer_exception_cannot_replace_a_refusal_or_undo_a_committed_charge(
    monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    f = await charge_fixture(monkeypatch)
    observation = cast(
        ModelBudgetObservation,
        Mock(
            refused=Mock(side_effect=RuntimeError("synthetic private exporter")),
            settled=Mock(side_effect=RuntimeError("synthetic private exporter")),
        ),
    )
    if phase == "refusal":
        ledger = await reservation_ledger(f, observation)
        f.sql.rows[ModelBudgetAccount][0].held_amount = f.sql.rows[ModelBudgetAccount][
            0
        ].limit_amount
        with pytest.raises(BudgetExhausted):
            await ledger.reserve(
                f.doc.scope.tenant_id, f.doc.operation_id, f.doc.request_hash, Decimal("0.1")
            )
        assert not f.sql.rows[ModelBudgetReservation]
    else:
        observe_charge(f, observation)
        first = await f.settle()
        assert first.state == "settled" and await f.settle() == first
        assert len(f.sql.rows[ModelBudgetSettlement]) == 1
        cast(Any, observation).settled.assert_called_once_with("primary", Decimal("0.01"))


@pytest.mark.parametrize("failure", ["span", "counter"])
def test_exporter_failures_are_bounded_and_no_private_exception_is_exported(
    monkeypatch: pytest.MonkeyPatch, probe: BudgetTelemetryProbe, failure: str
) -> None:
    def unavailable(*args: object, **kw: object) -> None:
        raise RuntimeError("synthetic private exporter payload")

    if failure == "span":
        monkeypatch.setattr(probe.observation._tracer, "start_as_current_span", unavailable)
    else:
        monkeypatch.setattr(probe.observation._confirmed, "add", unavailable)
    probe.observation.settled("primary", Decimal("0.01"))
    assert CONFIRMED not in probe.points()
    assert all(
        "synthetic private" not in span.to_json() for span in probe.exporter.get_finished_spans()
    )


async def test_real_cognition_factory_passes_the_observer_to_the_original_ledger(
    monkeypatch: pytest.MonkeyPatch, probe: BudgetTelemetryProbe
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        result = factory.cognitive_activities(
            generated_settings(),
            cast(AsyncEngine, None),
            cast(Client, None),
            closed_bindings(f),
            budget_observation=probe.observation,
        )
        assert (
            cast(SqlModelCallPreparer, result._preparer)._ledger._observation is probe.observation
        )
        assert not probe.points()
    finally:
        await f.http.aclose()


async def test_worker_entry_composes_budget_telemetry_before_activity_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    engine = Mock(dispose=AsyncMock())
    observability = create_noop_observability()
    monkeypatch.setattr(main, "configure_observability", lambda _: observability)
    monkeypatch.setattr(main, "create_database_engine", lambda _, **kw: engine)
    monkeypatch.setattr(Client, "connect", AsyncMock(return_value=Mock()))
    monkeypatch.setattr(main, "evaluation_activities", lambda *a, **kw: Mock())
    monkeypatch.setattr(main, "employee_publication_activities", lambda *a, **kw: Mock())

    class Composed(Exception):
        pass

    def capture(*a: object, **kw: object) -> None:
        assert isinstance(kw["budget_observation"], ModelBudgetTelemetry)
        raise Composed

    monkeypatch.setattr(main, "cognitive_activities", capture)
    try:
        with pytest.raises(Composed):
            await main.run_worker(
                generated_settings().model_copy(update={"runtime_profile": "m3"}),
                bindings=closed_bindings(f),
            )
        engine.dispose.assert_awaited_once()
    finally:
        await f.http.aclose()


def test_budget_metrics_are_private_and_keep_finite_exact_currency_and_dimension_sets() -> None:
    payload = (
        'gridcrew_model_budget_refusals_total{account_kind="daily"} 1\n'
        'gridcrew_model_budget_settlements_total{settlement_kind="primary",currency="CNY"} 1\n'
        'gridcrew_model_confirmed_cost_total{settlement_kind="additional",currency="CNY"} 1.2\n'
    )
    assert parse_gridcrew_metrics(payload) == ()
    assert len(parse_gridcrew_metrics(payload, include_model=True)) == 3


@pytest.mark.parametrize(
    "labels",
    [
        'settlement_kind="private",currency="CNY"',
        'settlement_kind="primary",currency="USD"',
        'settlement_kind="primary",currency="CNY",tenant_id="private"',
        'settlement_kind="primary",currency="CNY",currency="CNY"',
        'settlement_kind="primary"',
    ],
)
def test_unbounded_or_foreign_budget_metric_labels_are_not_readable(labels: str) -> None:
    assert (
        parse_gridcrew_metrics(
            f"gridcrew_model_confirmed_cost_total{{{labels}}} 1", include_model=True
        )
        == ()
    )
