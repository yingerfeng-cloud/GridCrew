"""Same-ledger test basis with real codecs/proof readers and explicit SQL/blob doubles."""

from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import fields
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_api.private_evidence import public_evidence_details
from gridcrew_application import IdempotencyConflict, InvalidMutation
from gridcrew_application.artifacts import ArtifactService, EvidenceRecord
from gridcrew_contracts.model_test_costs import TEST_COST_KIND
from gridcrew_contracts.model_usage import USAGE_KIND
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.model_budget import SqlModelBudgetLedger
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetReservationAccount,
    ModelBudgetSettlement,
)
from gridcrew_persistence.model_call_models import ModelCallAttempt, ModelCallStoredReceipt
from gridcrew_persistence.model_charges import charge_document
from gridcrew_persistence.model_test_costs import (
    SqlModelTestCosts,
)
from gridcrew_persistence.model_test_costs import (
    test_cost_document as calculation_document,
)
from gridcrew_persistence.model_usage import SqlModelUsageEstimates
from gridcrew_persistence.models import (
    ActivityOperation,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.py.persistence.tests.test_model_reference_usage import prepared


class Rows(list[Any]):
    def all(self) -> list[Any]:
        return list(self)


class SQL:
    """Owned software transaction; does not prove PostgreSQL triggers/concurrency."""

    def __init__(self, u: Any) -> None:
        self.u = u
        self.events: list[Any] = []
        self.settlements: list[Any] = []
        self.attempts = [u.attempt]
        self.fail_on: type[Any] | None = None
        self.run = WorkflowExecutionRun(
            tenant_id=u.task.tenant_id,
            task_id=u.task.id,
            run_id=str(uuid4()),
            run_generation=1,
            close_status="cancelled",
            closed_at=datetime.now(UTC),
        )
        self.chain = WorkflowExecutionChain(
            tenant_id=u.task.tenant_id,
            task_id=u.task.id,
            current_run_id=self.run.run_id,
            current_generation=1,
        )
        self.links = [
            ModelBudgetReservationAccount(
                tenant_id=u.task.tenant_id, reservation_id=u.reservation.id, account_id=a.id
            )
            for a in u.accounts
        ]
        u.reservation.amount, u.reservation.revision = Decimal("0.1"), 1
        for a in u.accounts:
            a.limit_amount, a.held_amount, a.settled_amount = (
                Decimal("1"),
                Decimal("0.1"),
                Decimal("0"),
            )
        self.pool = ModelBudgetPool(tenant_id=u.task.tenant_id, profile_key="m3-acceptance-v1")

    def __call__(self) -> Any:
        return self

    async def __aenter__(self) -> Any:
        return self

    async def __aexit__(self, *_: Any) -> None:
        pass

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        before = deepcopy(
            (
                self.u.accounts,
                self.u.reservation,
                self.settlements,
                self.u.evidence,
                self.u.usage_events,
                self.events,
            )
        )
        try:
            yield self
        except BaseException:
            (
                self.u.accounts,
                self.u.reservation,
                self.settlements,
                self.u.evidence,
                self.u.usage_events,
                self.events,
            ) = before
            raise

    def matches(self, rows: Any, query: Any) -> list[Any]:
        args = query.compile().params
        return [
            r
            for r in rows
            if all(
                getattr(r, k.rsplit("_", 1)[0]) in v
                if isinstance(v, list)
                else getattr(r, k.rsplit("_", 1)[0]) == v
                for k, v in args.items()
                if not k.startswith("param_")
            )
        ]

    async def scalar(self, query: Any) -> Any:
        model = query.column_descriptions[0].get("entity")
        if model is WorkflowExecutionChain:
            return self.chain
        if model is ModelBudgetPool:
            return self.pool
        if model is ActivityOperation:
            return self.u.operation
        if model is ModelBudgetSettlement:
            rows = self.matches(self.settlements, query)
            return rows[0] if rows else None
        return await self.u.scalar(query)

    async def scalars(self, query: Any) -> Any:
        model = query.column_descriptions[0]["entity"]
        if model is WorkflowExecutionRun:
            return [self.run]
        if model is ModelCallAttempt:
            return self.matches(self.attempts, query)
        if model is ModelBudgetReservationAccount:
            return [r.account_id for r in self.links]
        if model is ModelBudgetAccount:
            return Rows(self.u.accounts)
        return await self.u.scalars(query)

    async def get(self, model: Any, identity: Any) -> Any:
        return await self.u.get(model, identity)

    async def execute(self, *_: Any) -> None:
        pass

    def add(self, row: Any) -> None:
        if type(row) is self.fail_on:
            raise RuntimeError("synthetic.test-cost.transaction")
        if isinstance(row, ModelBudgetSettlement):
            self.settlements.append(row)
        else:
            self.u.add(row)

    async def flush(self) -> None:
        pass


async def setup(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, SQL, SqlModelBudgetLedger]:
    f = await prepared(monkeypatch)
    receipt = await f.u.record()
    # The transport writer and logical-call receipt store are distinct production ports.
    body = receipt.model_dump(mode="json")
    f.u.add(
        ModelCallStoredReceipt(
            id=uuid4(),
            tenant_id=f.u.task.tenant_id,
            call_id=f.u.call.id,
            attempt_number=receipt.attempt,
            body=body,
            checksum=payload_checksum(body),
        )
    )
    sql = SQL(f.u)
    assert isinstance(f.u.proof._usage, SqlModelUsageEstimates)
    proof = SqlModelTestCosts(f.u.proof._usage, enabled=True)
    ledger = SqlModelBudgetLedger(
        cast(async_sessionmaker[AsyncSession], sql), cast(Any, object()), test_costs=proof
    )
    return f, sql, ledger


async def settle(sql: SQL, ledger: SqlModelBudgetLedger) -> Any:
    r = sql.u.reservation
    return await ledger.record_test_cost(r.tenant_id, r.operation_id, r.request_hash)


async def test_test_cost_resolves_original_hold_idempotently_after_cancellation_without_bill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, sql, ledger = await setup(monkeypatch)
    assert (await settle(sql, ledger)).state == "settled"
    assert len(sql.settlements) == 1 and sql.settlements[0].kind == "test_calculation"
    for a in f.u.accounts:
        assert a.held_amount == 0 and a.settled_amount == Decimal("0.00001200")
    evidence = next(e for e in f.u.evidence.values() if e.source_kind == TEST_COST_KIND)
    doc = calculation_document(evidence)
    assert doc.actual_cost_status == "unknown" and doc.actual_amount_cny is None
    with pytest.raises(InvalidMutation):
        charge_document(evidence)
    record = EvidenceRecord(
        **{field.name: getattr(evidence, field.name) for field in fields(EvidenceRecord)}
    )
    public = public_evidence_details(record)
    assert public["calculated_amount_cny"] == "0.00001200"
    assert not {"usage_sources", "closed_run_id", "collector_principal_id"}.intersection(public)
    before = len(f.u.evidence), len(f.u.usage_events), f.u.reservation.revision
    await settle(sql, ledger)
    assert before == (len(f.u.evidence), len(f.u.usage_events), f.u.reservation.revision)
    assert len(sql.settlements) == 1


@pytest.mark.parametrize(
    "fault",
    [
        "open",
        "continuation",
        "missing_usage",
        "bad_usage",
        "price",
        "missing_receipt",
        "conflicting_receipt",
        "count",
        "additional_attempt",
        "legacy",
        "scope",
        "hash",
        "accounts",
    ],
)
async def test_unknown_or_misbound_sources_preserve_original_holds(
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    f, sql, ledger = await setup(monkeypatch)
    if fault == "open":
        sql.run.closed_at = None
    elif fault == "continuation":
        sql.chain.current_generation = 2
    elif fault in {"missing_usage", "bad_usage"}:
        key = next(k for k, e in f.u.evidence.items() if e.source_kind == USAGE_KIND)
        if fault == "missing_usage":
            del f.u.evidence[key]
        else:
            f.u.evidence[key].checksum = "f" * 64
    elif fault == "price":
        f.u.evidence[
            next(
                e
                for e in f.u.evidence
                if f.u.evidence[e].source_kind == "model_public_reference_price_v1"
            )
        ].verification_status = "unverified"
    elif fault == "missing_receipt":
        f.u.receipts.clear()
    elif fault == "conflicting_receipt":
        other = deepcopy(f.u.receipts[0])
        other.body = {**other.body, "provider_request_id": "conflicting"}
        other.checksum = payload_checksum(other.body)
        f.u.receipts.append(other)
    elif fault == "count":
        f.u.call.attempt_count = 2
    elif fault == "additional_attempt":
        other = deepcopy(f.u.attempt)
        other.number = 2
        sql.attempts.append(other)
        f.u.call.attempt_count = 2
    elif fault == "legacy":
        f.u.operation.external_receipt["profile"] = "gridcrew.model.preparation.v1"
    elif fault == "scope":
        f.u.operation.task_id = uuid4()
    elif fault == "hash":
        f.u.reservation.request_hash = "f" * 64
    else:
        sql.links.pop()
    with pytest.raises((InvalidMutation, IdempotencyConflict)):
        await settle(sql, ledger)
    assert not sql.settlements and sql.u.reservation.state == "held"
    assert not any(e.source_kind == TEST_COST_KIND for e in sql.u.evidence.values())
    assert all(a.held_amount == Decimal("0.1") and a.settled_amount == 0 for a in sql.u.accounts)


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_test_cost_mode_is_strictly_closed_before_reading_any_source(enabled: Any) -> None:
    proof = SqlModelTestCosts(cast(Any, object()), enabled=enabled)
    with pytest.raises(InvalidMutation, match="disabled"):
        await proof.verify(cast(Any, object()), cast(Any, object()))


async def test_ledger_requires_explicit_test_proof_port() -> None:
    ledger = SqlModelBudgetLedger(cast(Any, object()), cast(Any, object()))
    with pytest.raises(InvalidMutation, match="disabled"):
        await ledger.record_test_cost(uuid4(), uuid4(), "f" * 64)


async def test_later_test_calculation_preserves_already_settled_actual_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, sql, ledger = await setup(monkeypatch)
    r = sql.u.reservation
    r.state = "settled"
    # Explicit trusted prior bill boundary; the actual invoice verifier is tested separately.
    sql.settlements.append(
        ModelBudgetSettlement(
            id=uuid4(),
            tenant_id=r.tenant_id,
            reservation_id=r.id,
            kind="primary",
            amount=Decimal("0.01"),
            evidence_id=uuid4(),
            proof_hash="a" * 64,
        )
    )
    for a in sql.u.accounts:
        a.held_amount, a.settled_amount = Decimal("0"), Decimal("0.01")
    await settle(sql, ledger)
    assert len(sql.settlements) == 2
    assert all(a.held_amount == 0 and a.settled_amount == Decimal("0.01") for a in sql.u.accounts)


@pytest.mark.parametrize("copies", [2, 3])
async def test_duplicate_consistent_receipts_count_once_with_a_bounded_read(
    monkeypatch: pytest.MonkeyPatch,
    copies: int,
) -> None:
    _, sql, ledger = await setup(monkeypatch)
    for _ in range(copies - 1):
        duplicate = deepcopy(sql.u.receipts[0])
        duplicate.id = uuid4()
        sql.u.receipts.append(duplicate)
    if copies == 3:
        with pytest.raises(InvalidMutation, match="conflicting receipt"):
            await settle(sql, ledger)
        assert not sql.settlements
    else:
        await settle(sql, ledger)
        assert len(sql.settlements) == 1 and sql.settlements[0].amount == Decimal("0.00001200")


async def test_generic_evidence_creator_cannot_mint_budget_calculation() -> None:
    with pytest.raises(InvalidMutation, match="controlled runtime producer"):
        await ArtifactService.create_evidence(
            ArtifactService(
                cast(Any, None),
                cast(Any, None),
                cast(Any, None),
                environment="test",
                max_upload_bytes=1,
            ),
            cast(Any, None),
            workspace_id=None,
            source_kind=TEST_COST_KIND,
            source="caller",
            request_id=None,
            service_or_model_version=None,
            data_time=None,
            checksum="a" * 64,
            idempotency_key="software-only",
        )


async def test_failure_recording_same_ledger_row_rolls_back_evidence_counters_and_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, sql, ledger = await setup(monkeypatch)
    before = len(sql.u.evidence), len(sql.u.usage_events)
    sql.fail_on = ModelBudgetSettlement
    with pytest.raises(RuntimeError, match=r"synthetic\.test-cost\.transaction"):
        await settle(sql, ledger)
    assert before == (len(sql.u.evidence), len(sql.u.usage_events))
    assert not sql.settlements and sql.u.reservation.state == "held"
    assert all(a.held_amount == Decimal("0.1") and a.settled_amount == 0 for a in sql.u.accounts)
