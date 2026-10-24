"""Actual bill verification and immutable prior test basis; SQL/storage are software doubles."""

from decimal import Decimal, localcontext
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_contracts.model_test_costs import (
    TEST_COST_KIND,
    TEST_COST_SOURCE,
    TEST_COST_VERSION,
    ModelTestCostDocument,
)
from gridcrew_contracts.model_test_costs import (
    TestCostUsageReference as UsageReference,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.model_budget import BudgetBalance, BudgetExhausted
from gridcrew_persistence.model_budget_models import ModelBudgetSettlement
from gridcrew_persistence.models import Evidence

from tests.fixtures.m3_model_charges import attach_statement, charge_fixture


@pytest.mark.parametrize("calculated", ["0.005", "0.01", "0.08", "0"])
async def test_original_account_bill_replaces_prior_test_budget_basis_once(
    monkeypatch: pytest.MonkeyPatch,
    calculated: str,
) -> None:
    f = await charge_fixture(monkeypatch)
    inner = f.sql.inner
    assert inner.run.closed_at is not None
    # Explicit synthetic prior test producer. The actual invoice reader remains real.
    doc = ModelTestCostDocument(
        scope=f.doc.scope,
        task_id=f.doc.task_id,
        call_id=f.doc.call_id,
        operation_id=f.doc.operation_id,
        reservation_id=f.doc.reservation_id,
        request_hash=f.doc.request_hash,
        closed_run_id=inner.run.run_id,
        closed_run_generation=inner.run.run_generation,
        closed_at=inner.run.closed_at,
        usage_sources=(UsageReference(attempt=1, evidence_id=uuid4(), checksum="a" * 64),),
        calculated_amount_cny=Decimal(calculated),
        collector_principal_id=f.doc.collector_principal_id,
    )
    data, identity = doc.model_dump(mode="json"), doc.evidence_id()
    proof = Evidence(
        id=identity,
        tenant_id=doc.scope.tenant_id,
        organization_id=doc.scope.organization_id,
        workspace_id=doc.scope.workspace_id,
        source_kind=TEST_COST_KIND,
        source=TEST_COST_SOURCE,
        service_or_model_version=TEST_COST_VERSION,
        schema_version=1,
        request_id=str(identity),
        checksum=payload_checksum(data),
        verification_status="verified",
        verification_details=data,
        actor_id=doc.collector_principal_id,
        data_time=doc.closed_at,
        created_at=doc.closed_at,
    )
    f.sql.add(proof)
    f.sql.add(
        ModelBudgetSettlement(
            id=uuid4(),
            tenant_id=doc.scope.tenant_id,
            reservation_id=doc.reservation_id,
            kind="test_calculation",
            amount=doc.calculated_amount_cny,
            evidence_id=identity,
            proof_hash=proof.checksum,
        )
    )
    inner.reservation.state = "settled"
    for a in inner.accounts:
        a.held_amount, a.settled_amount = Decimal("0"), doc.calculated_amount_cny
    await f.settle()
    assert all(a.held_amount == 0 and a.settled_amount == f.doc.amount_cny for a in inner.accounts)
    assert {s.kind for s in f.sql.rows[ModelBudgetSettlement]} == {"primary", "test_calculation"}
    await f.settle()
    assert len(f.sql.rows[ModelBudgetSettlement]) == 2
    assert proof.verification_details == data and proof.checksum == payload_checksum(data)
    # A test calculation cannot supply the missing primary for an additional invoice.
    f.sql.rows[ModelBudgetSettlement] = [
        s for s in f.sql.rows[ModelBudgetSettlement] if s.kind != "primary"
    ]
    f.doc, f.evidence = await attach_statement(f.base, f.sql, f.statement, kind="additional")
    with pytest.raises(InvalidMutation, match="prior primary"):
        await f.settle(additional=True)


def test_actual_true_up_preserves_overrun_and_is_independent_of_decimal_context() -> None:
    with localcontext() as context:
        context.prec = 4
        value = BudgetBalance(Decimal("1"), Decimal("0.12345678"), Decimal("0.00000001"))
        actual = value.replace_calculation(Decimal("0.00000001"), Decimal("1.00000001"))
        assert actual.settled == Decimal("1.00000001")
        assert actual.held == Decimal("0.12345678")
        with pytest.raises(BudgetExhausted):
            actual.reserve(Decimal("0.00000001"))
        with pytest.raises(ValueError):
            value.replace_calculation(Decimal("0.1"), Decimal("0"))
