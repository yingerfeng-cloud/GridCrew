"""Confirmed billing verification, never proof of real account charges or native PostgreSQL."""

import hashlib
from dataclasses import replace
from decimal import Decimal
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_contracts.model_charges import CHARGE_KIND, ModelChargeStatement
from gridcrew_contracts.model_usage import USAGE_KIND
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetReservation,
    ModelBudgetSettlement,
)
from gridcrew_persistence.model_call_models import ModelCallAttempt, ModelCallStoredReceipt
from gridcrew_persistence.model_charges import SqlModelChargeVerification
from gridcrew_persistence.model_preparation import SqlModelCallPreparer
from gridcrew_persistence.models import (
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    AuditEvent,
    OutboxEvent,
)
from gridcrew_worker_agent import factory
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_cognitive_composition import closed_bindings
from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture
from tests.fixtures.m3_model_charges import attach_statement, charge_fixture


async def test_actual_wire_and_statement_bytes_settle_cancelled_task_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await charge_fixture(monkeypatch)
    inner = f.sql.inner
    inner.deny_original = True
    grant = await f.verify()
    assert grant.context.principal_id == inner.collector.principal_id
    before = len(f.sql.rows.get(AuditEvent, []))
    result = await f.settle()
    assert result.state == "settled" and await f.settle() == result
    assert len(f.sql.rows[ModelBudgetSettlement]) == 1
    assert len(f.sql.rows[AuditEvent]) == before + 1
    assert all(
        a.held_amount == 0 and a.settled_amount == Decimal("0.01")
        for a in f.sql.rows[ModelBudgetAccount]
    )
    # The original model receipt remains immutable and keeps its unknown actual cost.
    assert f.sql.inner.receipts[-1].body["cost"] == {
        "status": "unknown",
        "currency": None,
        "price_version": None,
        "estimated_amount": None,
        "actual_amount": None,
    }


@pytest.mark.parametrize(
    "change",
    [
        "kind",
        "amount",
        "checksum",
        "evidence_id",
        "source",
        "status",
        "collector",
        "scope",
        "scope_metadata",
        "run_open",
        "continued",
        "new_attempt",
        "unknown_receipt",
        "receipt_bytes",
        "send",
        "statement_bytes",
        "source_scope",
        "link",
        "creator",
        "permission",
        "account_graph",
    ],
)
async def test_unverified_or_incomplete_charge_cannot_release_any_reservation(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = await charge_fixture(monkeypatch)
    inner, sql = f.sql.inner, f.sql
    e = f.evidence
    if change in {"kind", "amount", "scope"}:
        values = (
            {"kind": "additional"}
            if change == "kind"
            else {"amount_cny": "0"}
            if change == "amount"
            else {
                "scope": {
                    **cast(dict[str, object], e.verification_details["scope"]),
                    "workspace_id": str(uuid4()),
                }
            }
        )
        e.verification_details = {**e.verification_details, **values}
        e.checksum = payload_checksum(e.verification_details)
    elif change == "checksum":
        e.checksum = "f" * 64
    elif change == "evidence_id":
        e.id = uuid4()
    elif change == "source":
        e.source_kind = "uploaded_estimate"
    elif change == "status":
        e.verification_status = "unverified"
    elif change == "collector":
        e.actor_id = uuid4()
    elif change == "scope_metadata":
        e.workspace_id = uuid4()
    elif change == "run_open":
        inner.run.close_status = inner.run.closed_at = None
    elif change == "continued":
        inner.run.close_status = "continued_as_new"
    elif change == "new_attempt":
        sql.rows[ModelCallAttempt].append(
            ModelCallAttempt(
                number=2,
                sent_at=inner.attempt.sent_at,
                tenant_id=inner.call.tenant_id,
                call_id=inner.call.id,
            )
        )
    elif change == "unknown_receipt":
        row = sql.rows[ModelCallStoredReceipt][-1]
        row.body = {**row.body, "outcome": "unknown", "provider_request_id": None}
        row.checksum = payload_checksum(row.body)
    elif change == "receipt_bytes":
        doc = next(
            x.verification_details
            for x in inner.evidence.values()
            if x.source_kind == "model_transport_observation_v1"
        )
        inner.blobs.data[str(doc["object_key"])] = b"changed"
    elif change == "send":
        inner.binding.checksum = "f" * 64
    elif change == "statement_bytes":
        version = f.base.delivery.f.store.versions[
            f.doc.statement.artifact_id, f.doc.statement.artifact_version
        ]
        f.base.delivery.f.blobs.data[version.object_key] = b"{}", "application/json"
    elif change == "source_scope":
        sql.rows[Artifact][-1].workspace_id = uuid4()
    elif change == "link":
        sql.rows[ArtifactEvidenceLink][-1].status = "revoked"
    elif change == "creator":
        sql.rows[Artifact][-1].created_by = uuid4()
    elif change == "permission":
        inner.grants = ()
    else:
        sql.rows[ModelBudgetAccount].pop()
    with pytest.raises((InvalidMutation, AuthorizationDenied, ArtifactStorageUnavailable)):
        await f.settle()
    assert not sql.rows.get(ModelBudgetSettlement)
    assert sql.rows[ModelBudgetReservation][0].state == "pending"
    assert all(
        a.held_amount == Decimal("0.1") and a.settled_amount == 0
        for a in sql.rows[ModelBudgetAccount]
    )


@pytest.mark.parametrize("field", ["target", "provider_request", "send_checksum", "request_hash"])
async def test_resealed_statement_cannot_adopt_another_send_or_original_receipt(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    f = await charge_fixture(monkeypatch)
    entry = f.statement.entries[0]
    if field == "target":
        entry = entry.model_copy(
            update={"target": entry.target.model_copy(update={"model": "foreign-model"})}
        )
    elif field == "provider_request":
        entry = entry.model_copy(update={"provider_request_id_checksum": "f" * 64})
    elif field == "send_checksum":
        entry = entry.model_copy(update={"send_checksum": "f" * 64})
    statement = f.statement.model_copy(
        update={
            "entries": (entry,),
            **({"request_hash": "f" * 64} if field == "request_hash" else {}),
        }
    )
    f.doc, f.evidence = await attach_statement(f.base, f.sql, statement, kind="primary")
    with pytest.raises(InvalidMutation):
        await f.settle()
    assert not f.sql.rows.get(ModelBudgetSettlement)


async def test_same_bill_entry_in_new_proof_cannot_be_charged_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await charge_fixture(monkeypatch)
    await f.settle()
    f.doc, f.evidence = await attach_statement(f.base, f.sql, f.statement, kind="additional")
    with pytest.raises(InvalidMutation, match="charged twice"):
        await f.settle(additional=True)
    assert len(f.sql.rows[ModelBudgetSettlement]) == 1


async def test_additional_real_account_entry_is_idempotent_and_records_overrun(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await charge_fixture(monkeypatch)
    await f.settle()
    entry = f.statement.entries[0].model_copy(
        update={
            "entry_key": hashlib.sha256(b"synthetic-late-account-charge").hexdigest(),
            "amount_cny": Decimal("1.2"),
        }
    )
    f.doc, f.evidence = await attach_statement(
        f.base,
        f.sql,
        f.statement.model_copy(update={"entries": (entry,)}),
        kind="additional",
    )
    await f.settle(additional=True)
    await f.settle(additional=True)
    assert len(f.sql.rows[ModelBudgetSettlement]) == 2
    assert all(
        a.settled_amount == Decimal("1.21") and a.held_amount == 0
        for a in f.sql.rows[ModelBudgetAccount]
    )


async def test_actual_confirmed_zero_is_distinct_from_missing_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await charge_fixture(monkeypatch)
    statement = f.statement.model_copy(
        update={
            "entries": (f.statement.entries[0].model_copy(update={"amount_cny": Decimal("0")}),)
        }
    )
    f.doc, f.evidence = await attach_statement(f.base, f.sql, statement, kind="primary")
    await f.settle()
    assert all(a.held_amount == 0 and a.settled_amount == 0 for a in f.sql.rows[ModelBudgetAccount])
    assert f.sql.rows[ModelBudgetSettlement][0].amount == Decimal("0")


async def test_multiple_line_items_for_one_native_attempt_are_summed_exactly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await charge_fixture(monkeypatch)
    first = f.statement.entries[0].model_copy(update={"amount_cny": Decimal("0.00000001")})
    second = first.model_copy(
        update={
            "entry_key": hashlib.sha256(b"synthetic-second-line-item").hexdigest(),
            "amount_cny": Decimal("0.12345678"),
        }
    )
    statement = f.statement.model_copy(update={"entries": (first, second)})
    f.doc, f.evidence = await attach_statement(f.base, f.sql, statement, kind="primary")
    await f.settle()
    assert f.sql.rows[ModelBudgetSettlement][0].amount == Decimal("0.12345679")


async def test_additional_charge_without_primary_proof_keeps_pending_funds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await charge_fixture(monkeypatch)
    f.doc, f.evidence = await attach_statement(f.base, f.sql, f.statement, kind="additional")
    with pytest.raises(InvalidMutation, match="prior primary"):
        await f.settle(additional=True)
    assert not f.sql.rows.get(ModelBudgetSettlement)


@pytest.mark.parametrize("model", [ModelBudgetSettlement, AuditEvent, OutboxEvent])
async def test_settlement_failure_rolls_back_balances_fact_and_outbox(
    monkeypatch: pytest.MonkeyPatch,
    model: type[object],
) -> None:
    f = await charge_fixture(monkeypatch)
    original_counts = {
        kind: len(f.sql.rows.get(kind, []))
        for kind in (ModelBudgetSettlement, AuditEvent, OutboxEvent)
    }
    assert f.sql.get_transaction() is None
    f.sql.fail_on = model
    with pytest.raises(RuntimeError, match=r"synthetic\.charge\.transaction"):
        await f.settle()
    assert f.sql.get_transaction() is None
    assert {kind: len(f.sql.rows.get(kind, [])) for kind in original_counts} == original_counts
    assert not f.sql.rows.get(ModelBudgetSettlement)
    assert all(
        a.held_amount == Decimal("0.1") and a.settled_amount == 0
        for a in f.sql.rows[ModelBudgetAccount]
    )

    # Retry after the explicit rollback uses the same original receipt, without
    # accepting a partial charge or counting the already committed result twice.
    f.sql.fail_on = None
    first = await f.settle()
    assert await f.settle() == first
    assert first.state == "settled" and f.sql.get_transaction() is None
    assert {kind: len(f.sql.rows.get(kind, [])) for kind in original_counts} == {
        kind: count + 1 for kind, count in original_counts.items()
    }
    assert all(
        a.held_amount == 0 and a.settled_amount == Decimal("0.01")
        for a in f.sql.rows[ModelBudgetAccount]
    )


@pytest.mark.parametrize(
    "kind",
    [
        CHARGE_KIND,
        " " + CHARGE_KIND + " ",
        USAGE_KIND,
        " " + USAGE_KIND + " ",
        "model_structured_repair_v1",
        " model_structured_repair_v1 ",
    ],
)
async def test_public_evidence_cannot_issue_private_account_confirmation(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    f = await charge_fixture(monkeypatch)
    with pytest.raises(InvalidMutation):
        await f.base.delivery.f.artifacts.create_evidence(
            f.sql.inner.collector,
            workspace_id=f.doc.scope.workspace_id,
            source_kind=kind,
            source="synthetic",
            request_id=None,
            service_or_model_version=None,
            data_time=None,
            checksum="f" * 64,
            idempotency_key="cannot-issue-private-account-confirmation",
        )


async def test_factory_selects_actual_verifier_when_no_custom_billing_asset_is_supplied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        bindings = replace(closed_bindings(f), charges=None)
        result = factory.cognitive_activities(
            generated_settings(), cast(AsyncEngine, None), cast(Client, None), bindings
        )
        assert result._preparer is not None
        admission = cast(SqlModelCallPreparer, result._preparer)._admission
        assert isinstance(admission._charges, SqlModelChargeVerification)
        assert (
            admission._charges._observations
            is cast(SqlAgentDecisionEvidence, result._runtime._decisions)._observations
        )
        assert not bindings.inventory.calls_enabled
    finally:
        await f.http.aclose()


@pytest.mark.parametrize("change", ["estimate", "negative", "precision", "float", "duplicates"])
async def test_statement_contract_does_not_convert_estimates_or_round_away_cost(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = await charge_fixture(monkeypatch)
    value = f.statement.model_dump()
    if change == "estimate":
        value["basis"] = "usage_times_price"
    elif change == "duplicates":
        value["entries"] = (f.statement.entries[0], f.statement.entries[0])
    else:
        entry = f.statement.entries[0].model_dump()
        entry["amount_cny"] = (
            Decimal("-1")
            if change == "negative"
            else Decimal("0.000000001")
            if change == "precision"
            else 0.01
        )
        value["entries"] = (entry,)
    with pytest.raises(ValueError):
        ModelChargeStatement.model_validate(value)


async def test_charge_sql_transaction_port_clears_completed_boundaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await charge_fixture(monkeypatch)
    assert f.sql.get_transaction() is None
    outer = f.sql.begin()
    async with outer:
        assert f.sql.get_transaction() is outer and outer.is_active
    assert f.sql.get_transaction() is None and not outer.is_active


@pytest.mark.parametrize("scan", ["not_scanned", "infected"])
async def test_statement_scan_port_cannot_bypass_production_clean_requirement(
    monkeypatch: pytest.MonkeyPatch,
    scan: str,
) -> None:
    f = await charge_fixture(monkeypatch)
    version = next(
        v for v in f.sql.rows[ArtifactVersion] if v.artifact_id == f.doc.statement.artifact_id
    )
    version.scan_status = scan
    with pytest.raises(InvalidMutation, match="Account statement Artifact"):
        await f.settle()
    assert f.sql.get_transaction() is None and not f.sql.rows.get(ModelBudgetSettlement)
    assert all(
        a.held_amount == Decimal("0.1") and a.settled_amount == 0
        for a in f.sql.rows[ModelBudgetAccount]
    )
