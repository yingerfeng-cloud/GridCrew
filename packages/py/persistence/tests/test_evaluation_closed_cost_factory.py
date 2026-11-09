"""Original cost codecs/ledger with explicit memory SQL/blob ports; no live proof."""

from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_config import Settings
from gridcrew_contracts.model_test_costs import TEST_COST_KIND
from gridcrew_contracts.model_usage import USAGE_KIND
from gridcrew_persistence.model_budget import BudgetAdmission, SqlModelBudgetLedger
from gridcrew_persistence.model_cost_collection import SqlClosedTaskTestCosts
from gridcrew_persistence.model_observations import ObservationBlobs, SqlModelTransportObservations
from gridcrew_persistence.model_reference_quotes import SqlModelReferenceQuotes
from gridcrew_persistence.model_test_costs import SqlModelTestCosts
from gridcrew_persistence.model_usage import SqlModelUsageEstimates
from gridcrew_worker_agent import evaluation_closed_costs as factory
from sqlalchemy.ext.asyncio import AsyncEngine

from packages.py.persistence.tests.test_model_test_costs import Rows, setup


def minimal_settings(profile: str = "m3") -> Settings:
    # Anything attempting to read a model/S3 credential or binding has no such
    # configuration available, rather than receiving a plausible placeholder.
    return cast(
        Settings, SimpleNamespace(runtime_profile=profile, env=SimpleNamespace(value="test"))
    )


def test_factory_constructs_only_original_ports_without_connecting() -> None:
    engine = cast(AsyncEngine, object())
    blobs = cast(ObservationBlobs, object())
    collector = cast(Any, object())
    port = factory.evaluation_closed_task_costs(minimal_settings(), engine, collector, blobs)
    assert isinstance(port, SqlClosedTaskTestCosts) and port._enabled is True
    ledger = port._ledger
    assert isinstance(ledger, SqlModelBudgetLedger)
    assert isinstance(ledger._admission, factory.DenyBudgetAdmission)
    costs = ledger._test_costs
    assert isinstance(costs, SqlModelTestCosts) and costs._enabled is True
    usage = costs._usage
    assert isinstance(usage, SqlModelUsageEstimates) and usage._estimated_inputs_enabled is True
    observations = usage._observations
    assert isinstance(observations, SqlModelTransportObservations)
    assert observations._blobs is blobs and observations._collector is collector
    assert observations._usage is None
    references = usage._references
    assert isinstance(references, SqlModelReferenceQuotes) and references._enabled is True
    assert references._collector is collector
    assert port._authorization is observations._authorization is references._authorization
    assert port._tasks._authorization is port._authorization
    assert ledger._sessions.kw["bind"] is engine
    assert ledger._sessions.kw["expire_on_commit"] is False


def test_non_m3_profile_rejects_before_port_construction(monkeypatch: pytest.MonkeyPatch) -> None:
    touched = Mock(side_effect=AssertionError("must not construct a session"))
    monkeypatch.setattr(factory, "async_sessionmaker", touched)
    with pytest.raises(InvalidMutation, match="explicit M3 profile"):
        factory.evaluation_closed_task_costs(
            minimal_settings("core"), cast(Any, None), cast(Any, None), cast(Any, None)
        )
    touched.assert_not_called()


async def test_admission_rejects_new_operations_and_all_actual_charges() -> None:
    admission: BudgetAdmission = factory.DenyBudgetAdmission()
    with pytest.raises(InvalidMutation, match="cannot admit a model operation"):
        await admission.verify_operation(cast(Any, None), cast(Any, None))
    for additional in (False, True):
        with pytest.raises(InvalidMutation, match="cannot admit an actual model charge"):
            await admission.verify_charge(
                cast(Any, None),
                cast(Any, None),
                cast(Any, None),
                Decimal("1"),
                additional=additional,
            )


async def composed_memory_port(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, Any]:
    f, sql, _ = await setup(monkeypatch)
    # Keep the factory's actual Sql* proof and ledger objects. Only the external
    # SQL/IAM/task-read ports use the same existing software sources as the
    # original test-cost tests.
    monkeypatch.setattr(factory, "async_sessionmaker", lambda *a, **k: sql)
    monkeypatch.setattr(factory, "AuthorizationService", lambda *a: f.u.authorization)
    port = factory.evaluation_closed_task_costs(
        minimal_settings(), cast(AsyncEngine, object()), f.u.collector, f.u.blobs
    )
    task = SimpleNamespace(
        id=f.u.task.id,
        tenant_id=f.u.task.tenant_id,
        organization_id=f.u.task.organization_id,
        workspace_id=f.u.task.workspace_id,
        employee_release_id=f.u.task.employee_release_id,
        owner_principal_id=f.u.task.owner_principal_id,
        execution=None,
    )
    monkeypatch.setattr(port._tasks, "get_task", AsyncMock(return_value=task))

    async def execute(query: Any, *args: Any) -> Any:
        if len(getattr(query, "column_descriptions", ())) == 3:
            return Rows([(f.u.call, f.u.operation, f.u.reservation)])
        return None

    monkeypatch.setattr(sql, "execute", execute)
    return f, sql, port


async def test_composed_original_collector_calculates_idempotently_without_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, sql, port = await composed_memory_port(monkeypatch)
    admission = port._ledger._admission
    verify_operation = AsyncMock(side_effect=AssertionError("no new operation"))
    verify_charge = AsyncMock(side_effect=AssertionError("no actual charge"))
    monkeypatch.setattr(admission, "verify_operation", verify_operation)
    monkeypatch.setattr(admission, "verify_charge", verify_charge)
    writes_before = f.u.blobs.writes
    result = await port.collect(f.u.collector, f.u.task.id)
    assert result.closure_recorded and (result.calculated, result.retained, result.legacy) == (
        1,
        0,
        0,
    )
    assert len(sql.settlements) == 1 and sql.settlements[0].kind == "test_calculation"
    assert sql.settlements[0].amount == Decimal("0.00001200")
    assert all(
        a.held_amount == 0 and a.settled_amount == Decimal("0.00001200") for a in f.u.accounts
    )
    evidence = next(e for e in f.u.evidence.values() if e.source_kind == TEST_COST_KIND)
    assert evidence.verification_details["actual_cost_status"] == "unknown"
    before = len(sql.settlements), len(f.u.evidence), len(f.u.usage_events)
    assert await port.collect(f.u.collector, f.u.task.id) == result
    assert before == (len(sql.settlements), len(f.u.evidence), len(f.u.usage_events))
    assert f.u.blobs.reads > 0 and f.u.blobs.writes == writes_before
    verify_operation.assert_not_awaited()
    verify_charge.assert_not_awaited()


@pytest.mark.parametrize("missing", ["closure", "receipt", "usage", "unsent"])
async def test_missing_original_sources_keep_hold(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    f, sql, port = await composed_memory_port(monkeypatch)
    if missing == "closure":
        sql.run.close_status, sql.run.closed_at = None, None
    elif missing == "receipt":
        f.u.receipts.clear()
    elif missing == "usage":
        for identity in [i for i, e in f.u.evidence.items() if e.source_kind == USAGE_KIND]:
            del f.u.evidence[identity]
    else:
        f.u.reservation.sent_at = None
        # A pending send with a missing marker remains unknown, not a known
        # never-sent held reservation eligible for the closed-Task refund path.
        f.u.reservation.state = "pending"
    result = await port.collect(f.u.collector, f.u.task.id)
    assert result.closure_recorded is (missing != "closure")
    assert result.calculated == 0 and result.retained == (0 if missing == "closure" else 1)
    assert not sql.settlements
    assert all(a.held_amount == Decimal("0.1") and a.settled_amount == 0 for a in f.u.accounts)


async def test_current_collector_revocation_is_not_silently_retained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, sql, port = await composed_memory_port(monkeypatch)
    f.u.grants = ()
    with pytest.raises(AuthorizationDenied):
        await port.collect(f.u.collector, f.u.task.id)
    assert not sql.settlements


async def test_changed_original_response_bytes_cannot_be_calculated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, sql, port = await composed_memory_port(monkeypatch)
    f.u.blobs.data[next(iter(f.u.blobs.data))] = b"changed"
    with pytest.raises(InvalidMutation, match="Stored model response metadata differs"):
        await port.collect(f.u.collector, f.u.task.id)
    assert not sql.settlements
    assert all(a.held_amount == Decimal("0.1") and a.settled_amount == 0 for a in f.u.accounts)
