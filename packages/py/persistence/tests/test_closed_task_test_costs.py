"""Actual same-ledger calculation through the bounded collector; SQL/IAM are explicit ports."""

from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.model_cost_collection import ModelTestCostUnavailable
from gridcrew_contracts.model_test_costs import TEST_COST_KIND
from gridcrew_contracts.model_usage import USAGE_KIND
from gridcrew_persistence.model_cost_collection import SqlClosedTaskTestCosts
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.py.persistence.tests.test_model_test_costs import Rows, setup


async def collector(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Any, Any, Any, SqlClosedTaskTestCosts]:
    f, sql, ledger = await setup(monkeypatch)
    request, u = f.u.context.request, f.u
    c = request.context
    task = SimpleNamespace(
        id=c.owner_id,
        tenant_id=c.scope.tenant_id,
        organization_id=c.scope.organization_id,
        workspace_id=c.scope.workspace_id,
        employee_release_id=c.release.object_id,
        owner_principal_id=u.collector.principal_id,
        execution=None,
    )

    async def execute(query: Any, *args: Any) -> Any:
        if len(getattr(query, "column_descriptions", ())) == 3:
            return Rows([(u.call, u.operation, u.reservation)])

    monkeypatch.setattr(sql, "execute", execute)
    value = SqlClosedTaskTestCosts(
        cast(async_sessionmaker[AsyncSession], sql),
        u.authorization,
        cast(Any, SimpleNamespace(get_task=AsyncMock(return_value=task))),
        ledger,
        enabled=True,
    )
    return f, sql, ledger, value


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_collection_defaults_closed_before_scope_or_source_reads(enabled: Any) -> None:
    port = SqlClosedTaskTestCosts(None, None, None, None, enabled=enabled)  # type: ignore[arg-type]
    with pytest.raises(InvalidMutation, match="disabled"):
        await port.collect(None, uuid4())  # type: ignore[arg-type]


async def test_closed_task_collection_reuses_original_ledger_and_receipts_idempotently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, sql, _, port = await collector(monkeypatch)
    result = await port.collect(f.u.collector, f.u.task.id)
    assert result.closure_recorded and (result.calculated, result.retained, result.legacy) == (
        1,
        0,
        0,
    )
    assert len(sql.settlements) == 1 and sql.settlements[0].kind == "test_calculation"
    assert all(
        a.held_amount == 0 and a.settled_amount == Decimal("0.00001200") for a in f.u.accounts
    )
    evidence = next(e for e in f.u.evidence.values() if e.source_kind == TEST_COST_KIND)
    assert evidence.verification_details["actual_cost_status"] == "unknown"
    before = len(sql.settlements), len(f.u.evidence), len(f.u.usage_events)
    assert await port.collect(f.u.collector, f.u.task.id) == result
    assert before == (len(sql.settlements), len(f.u.evidence), len(f.u.usage_events))


@pytest.mark.parametrize("missing", ["closure", "receipt", "usage", "unsent"])
async def test_missing_facts_retain_funds_without_becoming_zero_or_advancing_task(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    f, sql, _, port = await collector(monkeypatch)
    if missing == "closure":
        sql.run.close_status, sql.run.closed_at = None, None
    elif missing == "receipt":
        f.u.receipts.clear()
    elif missing == "usage":
        for identity in [i for i, e in f.u.evidence.items() if e.source_kind == USAGE_KIND]:
            del f.u.evidence[identity]
    else:
        f.u.reservation.sent_at = None
    before = deepcopy(
        (sql.run.close_status, sql.run.closed_at, f.u.reservation.state, f.u.reservation.amount)
    )
    result = await port.collect(f.u.collector, f.u.task.id)
    assert result.closure_recorded is (missing != "closure")
    assert result.calculated == 0 and result.retained == (0 if missing == "closure" else 1)
    assert not sql.settlements
    assert all(a.held_amount == Decimal("0.1") and a.settled_amount == 0 for a in f.u.accounts)
    assert before == (
        sql.run.close_status,
        sql.run.closed_at,
        f.u.reservation.state,
        f.u.reservation.amount,
    )


@pytest.mark.parametrize(
    "fault", ["request", "preparation", "reservation_scope", "revoked", "conflict"]
)
async def test_invalid_or_denied_sources_are_not_silently_reclassified_as_retained(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    f, sql, ledger, port = await collector(monkeypatch)
    if fault == "request":
        f.u.call.request_hash = "f" * 64
    elif fault == "preparation":
        f.u.operation.result_digest = "f" * 64
    elif fault == "reservation_scope":
        f.u.reservation.tenant_id = uuid4()
    elif fault == "revoked":
        monkeypatch.setattr(
            port._authorization, "authorize", AsyncMock(side_effect=AuthorizationDenied("revoked"))
        )
    else:
        monkeypatch.setattr(
            ledger,
            "record_test_cost",
            AsyncMock(side_effect=InvalidMutation("contradictory source")),
        )
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await port.collect(f.u.collector, f.u.task.id)
    assert not sql.settlements and all(a.held_amount == Decimal("0.1") for a in f.u.accounts)


async def test_only_explicit_unavailable_source_is_retained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, sql, ledger, port = await collector(monkeypatch)
    monkeypatch.setattr(
        ledger,
        "record_test_cost",
        AsyncMock(side_effect=ModelTestCostUnavailable("missing source")),
    )
    result = await port.collect(f.u.collector, f.u.task.id)
    assert result.closure_recorded and result.retained == 1 and result.calculated == 0
    assert not sql.settlements
