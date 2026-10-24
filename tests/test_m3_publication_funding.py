"""Actual finance/IAM/SQL/read-route checks over explicit software storage/clock ports."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from gridcrew_api.app import _register_exception_handlers, _register_middleware
from gridcrew_api.publication_funding_routes import register_publication_funding_routes
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceNotFound
from gridcrew_application.publication_funding import (
    PublicationFundingUnavailable,
    assess_funding,
)
from gridcrew_observability import create_noop_observability
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetReservation,
    ModelBudgetReservationAccount,
    ModelBudgetSettlement,
)
from gridcrew_persistence.model_test_costs import SqlModelTestCosts
from gridcrew_persistence.model_usage import SqlModelUsageEstimates
from gridcrew_persistence.models import ActivityOperation
from gridcrew_persistence.publication_funding import SqlPublicationFundingReader
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import SQLAlchemyError

from tests.fixtures.m3_publication_funding import PublisherFixture


@pytest.fixture
def f() -> Iterator[PublisherFixture]:
    value = PublisherFixture()
    yield value
    value.sql.engine.dispose()


def mutate(f: PublisherFixture, statement: Any) -> None:
    """Mutate only the owned in-memory counterexample schema, never an external database."""
    with f.sql.engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA query_only=OFF")
        connection.execute(statement)


async def test_ledger_is_recomputed_without_mutation_and_never_returns_other_task_balances(
    f: PublisherFixture,
) -> None:
    with f.sql.engine.connect() as connection:
        before = connection.execute(select(ModelBudgetAccount.__table__)).all()
    value = await f.service.read(f.subject, f.history.receipt.release_id)
    assert value.status == "passed" and value.publication_qualification == "not_issued"
    assert not value.reasons and value.source_checksum is not None
    assert set(value.model_dump()) == {
        "release_id",
        "employee_id",
        "tenant_id",
        "candidate_checksum",
        "profile_key",
        "status",
        "reasons",
        "source_checksum",
        "observed_at",
        "scope",
        "publication_qualification",
    }
    assert f.sql.transactions == 2
    assert sum(q.startswith("SET TRANSACTION") for q in f.sql.queries) == 2
    with f.sql.engine.connect() as connection:
        assert connection.execute(select(ModelBudgetAccount.__table__)).all() == before


@pytest.mark.parametrize("actual", [None, "0.1", "0.6"])
async def test_explicit_test_basis_uses_same_accounts_without_counting_both_sources(
    f: PublisherFixture,
    actual: str | None,
) -> None:
    mutate(f, update(ModelBudgetSettlement).values(kind="test_calculation"))
    mutate(
        f,
        update(ActivityOperation).values(
            external_receipt={"profile": "gridcrew.model.preparation.v2"}
        ),
    )
    assert (await f.reader.read(f.subject.tenant_id)).invalid_reservations == 1  # type: ignore[union-attr]
    if actual is not None:
        with f.sql.engine.begin() as c:
            original = c.execute(select(ModelBudgetSettlement.__table__)).mappings().one()
        mutate(
            f,
            insert(ModelBudgetSettlement).values(
                **{
                    **dict(original),
                    "id": uuid4(),
                    "kind": "primary",
                    "evidence_id": uuid4(),
                    "amount": Decimal(actual),
                }
            ),
        )
        mutate(f, update(ModelBudgetAccount).values(settled_amount=Decimal(actual)))
    reader = SqlPublicationFundingReader(f.reader.sessions, test_costs_enabled=True)
    facts = await reader.read(f.subject.tenant_id)
    assert facts is not None and facts.invalid_reservations == (1 if actual == "0.6" else 0)
    assert all(
        a.recomputed_settled == Decimal(actual or "0.4") == a.settled for a in facts.accounts
    )
    proof = SqlModelTestCosts(cast(SqlModelUsageEstimates, None), enabled=True)
    async with f.reader.sessions() as session:
        if actual == "0.6":
            with pytest.raises(InvalidMutation, match="discrepancy"):
                await proof.assert_available(session, f.subject.tenant_id)
        else:
            await proof.assert_available(session, f.subject.tenant_id)


@pytest.mark.parametrize("kind,amount", [("total", "500.00000001"), ("daily", "100.00000001")])
async def test_shared_total_and_daily_overruns_are_preserved_not_hidden_by_a_run_subtotal(
    f: PublisherFixture, kind: str, amount: str
) -> None:
    charge = Decimal(amount)
    mutate(f, update(ModelBudgetSettlement).values(amount=charge))
    mutate(f, update(ModelBudgetAccount).values(settled_amount=charge))
    value = await f.service.read(f.subject, f.history.receipt.release_id)
    assert value.status == "failed" and "funding_ceiling_exceeded" in value.reasons
    assert not any("amount" in k or "balance" in k for k in value.model_dump())
    assert kind in {"total", "daily"}


async def test_total_cap_cannot_be_bypassed_by_splitting_charges_across_days_or_tasks(
    f: PublisherFixture,
) -> None:
    f.sql.total_overrun_across_six_days()
    facts = await f.reader.read(f.subject.tenant_id)
    assert facts is not None and facts.reservation_count == 501
    assert all(a.settled <= a.limit for a in facts.accounts if a.kind == "daily")
    assert facts.invalid_reservations == facts.unresolved_reservations == 0
    assert assess_funding(facts) == ("failed", ("funding_ceiling_exceeded",))


@pytest.mark.parametrize("state", ["held", "pending"])
async def test_unsettled_reservations_remain_unknown_even_when_counters_balance(
    f: PublisherFixture, state: str
) -> None:
    mutate(f, delete(ModelBudgetSettlement))
    mutate(
        f,
        update(ModelBudgetReservation).values(
            state=state, sent_at=f.sql.clock if state == "pending" else None
        ),
    )
    mutate(
        f, update(ModelBudgetAccount).values(settled_amount=Decimal("0"), held_amount=Decimal("1"))
    )
    value = await f.service.read(f.subject, f.history.receipt.release_id)
    assert value.status == "unknown" and value.reasons == ("funding_reservations_unresolved",)


@pytest.mark.parametrize(
    "fault",
    [
        "counter",
        "missing_dimension",
        "operation",
        "day",
        "calendar_boundary",
        "limit",
        "settlement_state",
    ],
)
async def test_corrupted_or_misbound_ledger_facts_never_produce_passing_observation(
    f: PublisherFixture, fault: str
) -> None:
    if fault == "counter":
        mutate(
            f,
            update(ModelBudgetAccount)
            .where(ModelBudgetAccount.kind == "total")
            .values(settled_amount=Decimal("0")),
        )
    elif fault == "missing_dimension":
        mutate(
            f,
            delete(ModelBudgetReservationAccount).where(
                ModelBudgetReservationAccount.account_id == UUID(int=13)
            ),
        )
    elif fault == "operation":
        mutate(f, update(ActivityOperation).values(target_id=uuid4()))
    elif fault == "day":
        mutate(
            f,
            update(ModelBudgetAccount)
            .where(ModelBudgetAccount.kind == "daily")
            .values(bucket_key="daily:2026-10-20"),
        )
    elif fault == "calendar_boundary":
        mutate(f, update(ModelBudgetReservation).values(sent_at=f.sql.clock + timedelta(hours=23)))
    elif fault == "limit":
        mutate(
            f,
            update(ModelBudgetAccount)
            .where(ModelBudgetAccount.kind == "total")
            .values(limit_amount=Decimal("501")),
        )
    else:
        mutate(f, update(ModelBudgetReservation).values(state="released", sent_at=None))
    value = await f.service.read(f.subject, f.history.receipt.release_id)
    assert value.status == "failed"


@pytest.mark.parametrize("fault", ["missing", "foreign"])
async def test_missing_or_foreign_shared_root_is_unknown_and_cannot_mint_a_second_pool(
    f: PublisherFixture, fault: str
) -> None:
    mutate(
        f,
        delete(ModelBudgetPool)
        if fault == "missing"
        else update(ModelBudgetPool).values(tenant_id=uuid4()),
    )
    value = await f.service.read(f.subject, f.history.receipt.release_id)
    assert value.status == "unknown" and value.source_checksum is None
    assert value.reasons == ("funding_not_enrolled",)
    assert all("model_budget_accounts" not in q for q in f.sql.queries)


@pytest.mark.parametrize("fault", ["precision", "nan", "count", "date", "bound"])
async def test_malformed_or_truncated_sources_are_errors_not_zero_spend(
    f: PublisherFixture, fault: str
) -> None:
    facts = await f.reader.read(f.subject.tenant_id)
    assert facts is not None
    if fault == "count":
        facts = replace(facts, reservation_count=-1)
    elif fault == "bound":
        facts = replace(facts, reservation_count=65537)
    else:
        account = facts.accounts[0]
        if fault == "date":
            index = next(i for i, a in enumerate(facts.accounts) if a.kind == "daily")
            accounts = list(facts.accounts)
            accounts[index] = replace(accounts[index], bucket="daily:2026-99-99")
            facts = replace(facts, accounts=tuple(accounts))
        else:
            accounts = list(facts.accounts)
            accounts[0] = replace(
                account, held=Decimal("NaN") if fault == "nan" else Decimal("0.000000001")
            )
            facts = replace(facts, accounts=tuple(accounts))
    with pytest.raises(PublicationFundingUnavailable if fault == "bound" else InvalidMutation):
        assess_funding(facts)


@pytest.mark.parametrize("fault", ["automatic", "workspace_only", "revoked"])
async def test_publish_authority_is_explicit_and_organization_scoped_before_any_ledger_read(
    f: PublisherFixture, fault: str
) -> None:
    setattr(f, fault, True)
    with pytest.raises(AuthorizationDenied):
        await f.service.read(f.subject, f.history.receipt.release_id)
    assert not f.sql.queries
    assert f.denials


async def test_foreign_tenant_and_revoked_candidates_cannot_read_shared_funding(
    f: PublisherFixture,
) -> None:
    with pytest.raises(ResourceNotFound):
        await f.service.read(replace(f.subject, tenant_id=uuid4()), f.history.receipt.release_id)
    f.history = f.history.model_copy(update={"status": "revoked"})
    with pytest.raises(InvalidMutation):
        await f.service.read(f.subject, f.history.receipt.release_id)
    assert not f.sql.queries


@pytest.mark.parametrize("fault", ["ledger", "iam", "candidate"])
async def test_mid_read_changes_reject_the_whole_observation(
    f: PublisherFixture, fault: str
) -> None:
    original = f.reader

    class ChangingReader:
        calls = 0

        async def read(self, tenant: UUID) -> Any:
            result = await original.read(tenant)
            self.calls += 1
            if self.calls == 1:
                if fault == "ledger":
                    mutate(
                        f,
                        update(ModelBudgetAccount)
                        .where(ModelBudgetAccount.kind == "total")
                        .values(settled_amount=Decimal("0")),
                    )
                elif fault == "iam":
                    f.revoked = True
                else:
                    f.history = f.history.model_copy(update={"status": "revoked"})
            return result

    f.service.reader = ChangingReader()
    with pytest.raises(AuthorizationDenied if fault == "iam" else InvalidMutation):
        await f.service.read(f.subject, f.history.receipt.release_id)


async def test_snapshot_clock_changes_do_not_disguise_or_invent_ledger_changes(
    f: PublisherFixture,
) -> None:
    a = await f.reader.read(f.subject.tenant_id)
    f.sql.clock += timedelta(seconds=1)
    b = await f.reader.read(f.subject.tenant_id)
    assert a is not None and b is not None and a.observed_at != b.observed_at
    assert a.checksum == b.checksum


async def test_sql_failures_return_bounded_unavailable_without_driver_details(
    f: PublisherFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(_: Any) -> Any:
        raise SQLAlchemyError("synthetic-private-driver-marker")

    monkeypatch.setattr(f.sql, "scalar", fail)
    with pytest.raises(PublicationFundingUnavailable, match="ledger is unavailable") as error:
        await f.reader.read(f.subject.tenant_id)
    assert "synthetic-private-driver-marker" not in str(error.value)


async def test_http_source_checks_are_private_and_cannot_accept_publish_or_score_writes(
    f: PublisherFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def reader(_: Any) -> SqlPublicationFundingReader:
        return f.reader

    monkeypatch.setattr(SqlPublicationFundingReader, "from_engine", staticmethod(reader))

    async def subject() -> Any:
        return f.subject

    app = FastAPI()
    app.state.runtime = SimpleNamespace(
        authorization=f.authorization,
        assembly_drafts=f.assembly,
        engine=object(),
        observability=create_noop_observability(),
    )
    app.state.settings = SimpleNamespace(api_maintenance_mode=False)
    register_publication_funding_routes(app, subject)
    _register_exception_handlers(app)
    _register_middleware(app)
    path = f"/api/v1/employee-releases/{f.history.receipt.release_id}/publication-funding-check"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        response = await client.get(path)
        assert response.status_code == 200 and response.json()["status"] == "passed"
        assert (
            response.headers["cache-control"] == "no-store" and "Cookie" in response.headers["vary"]
        )
        assert (await client.post(path, json={"passed": True, "amount": 0})).status_code == 405
        f.revoked = True
        response = await client.get(path)
        assert response.status_code == 403 and response.headers["cache-control"] == "no-store"
