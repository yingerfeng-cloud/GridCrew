"""Real publication/read algorithms with explicit positive result, SQL and lock ports."""

from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_application.employee_publications import require_complete_publication_result
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_results import EvaluationResultService
from gridcrew_application.publication_funding import PublicationFundingService, assess_funding
from gridcrew_application.registry_resolution import DeploymentCatalog
from gridcrew_contracts.employee_publications import RequestEmployeePublication
from gridcrew_persistence.employee_publication_factory import (
    PreparedReferencePublicationComposition,
    SqlPublicationComposition,
)
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetReservation,
    ModelBudgetReservationAccount,
    ModelBudgetSettlement,
)
from gridcrew_persistence.publication_funding import SqlPublicationFundingReader
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from tests.fixtures.m3_employee_publications import PublicationFixture
from tests.fixtures.m3_evaluation_comparisons import rebuild_view
from tests.fixtures.m3_publication_funding import PublisherFixture


@pytest.fixture
def funding() -> Iterator[PublisherFixture]:
    f = PublisherFixture()
    yield f
    f.sql.engine.dispose()


def retained(f: PublisherFixture) -> None:
    with f.sql.engine.begin() as db:
        db.execute(delete(ModelBudgetSettlement))
        db.execute(update(ModelBudgetReservation).values(state="pending"))
        db.execute(
            update(ModelBudgetAccount).values(held_amount=Decimal("1"), settled_amount=Decimal("0"))
        )


def reference_funding(f: PublisherFixture) -> None:
    f.reader = SqlPublicationFundingReader(f.reader.sessions, test_costs_enabled=True)
    f.service = PublicationFundingService(
        f.authorization, f.assembly, f.reader, test_costs_enabled=True
    )


async def test_retained_funding_is_observed_without_inventing_a_bill_or_releasing_money(
    funding: PublisherFixture,
) -> None:
    f = funding
    retained(f)
    legacy = await f.service.read(f.subject, f.history.receipt.release_id)
    assert legacy.status == "unknown" and legacy.reasons == ("funding_reservations_unresolved",)
    reference_funding(f)
    value = await f.service.read(f.subject, f.history.receipt.release_id)
    assert value.status == "passed" and value.verification_basis == "bounded_test_ledger"
    assert (
        value.retained_reservations == "present" and value.publication_qualification == "not_issued"
    )
    facts = await f.reader.read(f.subject.tenant_id)
    assert facts is not None and facts.unresolved_reservations == 1
    assert all(a.held == a.recomputed_held == Decimal("1") for a in facts.accounts)
    assert all(a.settled == a.recomputed_settled == Decimal("0") for a in facts.accounts)
    with pytest.raises(InvalidMutation, match="verification basis"):
        assess_funding(facts)
    assert assess_funding(facts, test_costs_enabled=True) == ("passed", ())
    assert facts.checksum != replace(facts, test_costs_enabled=False).checksum
    assert not any(
        k in value.model_dump_json()
        for k in ("held_amount", "settled_amount", "reservation_count", "account_id")
    )


@pytest.mark.parametrize("damage", ["graph", "counter", "limit", "ceiling"])
async def test_retained_mode_still_rejects_invalid_graphs_counters_and_authorized_caps(
    funding: PublisherFixture,
    damage: str,
) -> None:
    f = funding
    retained(f)
    with f.sql.engine.begin() as db:
        if damage == "graph":
            db.execute(
                delete(ModelBudgetReservationAccount).where(
                    ModelBudgetReservationAccount.account_id
                    == select(ModelBudgetAccount.id).limit(1).scalar_subquery()
                )
            )
        elif damage == "counter":
            db.execute(update(ModelBudgetAccount).values(held_amount=Decimal("0.5")))
        elif damage == "limit":
            db.execute(
                update(ModelBudgetAccount)
                .where(ModelBudgetAccount.kind == "total")
                .values(limit_amount=Decimal("501"))
            )
        else:
            db.execute(update(ModelBudgetReservation).values(amount=Decimal("1.01")))
            db.execute(
                update(ModelBudgetAccount).values(
                    held_amount=Decimal("1.01"), limit_amount=Decimal("1")
                )
            )
    reference_funding(f)
    result = await f.service.read(f.subject, f.history.receipt.release_id)
    assert result.status == "failed" and result.reasons
    assert (
        result.retained_reservations == "present"
        and result.publication_qualification == "not_issued"
    )


async def test_mode_cannot_be_selected_using_a_legacy_aggregate(funding: PublisherFixture) -> None:
    f = funding
    f.service._test_costs_enabled = True
    with pytest.raises(InvalidMutation, match="verification basis"):
        await f.service.read(f.subject, f.history.receipt.release_id)


async def test_new_publication_uses_same_atomic_facts_while_actual_billing_remains_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = PublicationFixture(monkeypatch, passed=True, usage_based=True)
    value = f.reader.views[f.right.run.snapshot.run_id]
    assert value.judgment.status == "passed" and value.judgment.total_cost.actual_amount_cny is None
    with pytest.raises(InvalidMutation, match="disabled"):
        require_complete_publication_result(value)
    require_complete_publication_result(value, allow_usage_based=True)
    op = await f.prepare()
    result = await f.execute(op)
    assert result.decision == "passed" and result.publication_id is not None
    assert f.count("employee_release_publications") == f.count("evaluation_gate_decisions") == 1
    assert f.count("audit_events") == f.count("outbox_events") == 2
    with f.sql.engine.connect() as db:
        source = db.scalar(select(f.sql.schema.tables["evaluation_gate_decisions"].c.source))
    assert isinstance(source, dict)
    assert source["evaluation_basis"] == "observed_usage_reference_v2"
    assert source["funding"]["verification_basis"] == "bounded_test_ledger"
    assert source["funding"]["retained_reservations"] == "absent"
    f.service._allow_usage_based = f.store._allow_usage_based = False
    assert await f.execute(op) == result  # Completed facts are recovered, never re-published.
    assert f.count("employee_workspace_activations") == 0


@pytest.mark.parametrize("damage", ["missing_exposure", "zero_model", "round_total", "latency"])
def test_a_self_consistent_partial_pass_cannot_satisfy_the_new_publication_gate(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f = PublicationFixture(monkeypatch, passed=True, usage_based=True)
    body = f.reader.views[f.right.run.snapshot.run_id].model_dump(mode="json")
    j = body["judgment"]
    if damage == "missing_exposure":
        j["cases"][0].pop("test_budget_exposure_ceiling_cny")
    elif damage == "zero_model":
        next(c for c in j["cases"] if c["normal_routing_case"])["model_send_count"] = 0
    elif damage == "round_total":
        j["rounds"][0]["test_budget_exposure_ceiling_cny"] = "5"
    else:
        j["rounds"][0].pop("latency")
    value = rebuild_view(body)
    assert value.judgment.status == "passed"
    with pytest.raises(InvalidMutation, match="mandatory dimension"):
        require_complete_publication_result(value, allow_usage_based=True)


async def test_a_new_rules_result_that_is_unknown_is_recorded_without_publication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = PublicationFixture(monkeypatch, usage_based=True)
    result = await f.execute(await f.prepare())
    assert result.decision == "unknown" and result.publication_id is None
    assert result.reasons == ("evaluation_not_passed",)
    assert f.count("employee_release_publications") == 0


@pytest.mark.parametrize("boundary", ["service", "store", "funding_basis", "atomic_basis"])
async def test_new_mode_cannot_cross_an_unselected_or_changed_publication_boundary(
    monkeypatch: pytest.MonkeyPatch,
    boundary: str,
) -> None:
    f = PublicationFixture(monkeypatch, passed=True, usage_based=True)
    if boundary == "service":
        f.service._allow_usage_based = False
        with pytest.raises(InvalidMutation, match="disabled"):
            await f.prepare()
        assert f.count("employee_publication_operations") == 0
        return
    op = await f.prepare()
    if boundary == "store":
        f.store._allow_usage_based = False
    elif boundary == "funding_basis":
        f.service.funding._test_costs_enabled = False
        cast(SqlPublicationFundingReader, f.service.funding.reader)._test_costs_enabled = False
    else:
        original = f.store.funding.read_in_session

        async def changed(session: AsyncSession, tenant: UUID, **kwargs: Any) -> Any:
            facts = await original(session, tenant, **kwargs)
            assert facts is not None
            return replace(facts, test_costs_enabled=False)

        monkeypatch.setattr(f.store.funding, "read_in_session", changed)
    with pytest.raises(InvalidMutation, match="verification"):
        await f.execute(op)
    assert f.count("employee_release_publications") == f.count("evaluation_gate_decisions") == 0
    assert f.count("audit_events") == f.count("outbox_events") == 1


async def test_new_mode_upgrade_still_requires_original_comparison_and_keeps_the_old_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = PublicationFixture(monkeypatch, passed=True, usage_based=True)
    left = f.left.candidate.receipt
    d = f.reader.views[f.left.run.snapshot.run_id].receipt.document
    request = RequestEmployeePublication(
        candidate_checksum=left.checksum,
        dependency_checksum=left.snapshot.dependency_checksum,
        evaluation_run_id=d.run_id,
        evaluation_result_id=d.result_id,
    )
    first = await f.execute(
        await f.service.request(f.subject, left.release_id, request, "first-usage-version")
    )
    assert first.decision == "passed"
    blocked = await f.execute(await f.prepare(key="missing-usage-comparison"))
    assert blocked.decision == "unknown" and "comparison_required" in blocked.reasons
    result = await f.execute(await f.prepare(comparison=True, key="compared-usage-upgrade"))
    assert result.decision == "passed" and f.count("employee_release_publications") == 2
    assert f.count("employee_workspace_activations") == 0


async def test_prepared_composition_reuses_the_product_graph_and_leaves_registered_defaults_closed(
    funding: PublisherFixture,
) -> None:
    engine = create_async_engine("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture")
    # Construction-only dependency ports. The test must make no database or network call.
    catalog = cast(DeploymentCatalog, object())
    targets = cast(ConnectorTargetCatalog, object())
    try:
        old = SqlPublicationComposition(engine, funding.authorization, catalog, targets)
        assert old.rules is pinned_evaluation_rules
        assert old.funding._test_costs_enabled is False and old.store._allow_usage_based is False
        with pytest.raises(InvalidMutation, match="disabled"):
            PreparedReferencePublicationComposition(engine, funding.authorization, catalog, targets)
        prepared = PreparedReferencePublicationComposition(
            engine, funding.authorization, catalog, targets, enabled=True
        )
        assert prepared.rules().uses_observed_usage
        assert (
            prepared.funding._test_costs_enabled is True
            and prepared.store._allow_usage_based is True
        )
        results = cast(
            EvaluationResultService,
            SimpleNamespace(_artifacts=object(), _access=SimpleNamespace(queries=object())),
        )
        service = prepared.service(results)
        assert service._allow_usage_based is True and service.current_rules().uses_observed_usage
        assert service.funding is prepared.funding and service.store is prepared.store
    finally:
        await engine.dispose()
