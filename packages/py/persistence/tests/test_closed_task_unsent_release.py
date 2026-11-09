"""Real ledger transitions with explicit synthetic SQL/IAM ports; no provider requests."""

from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.model_cost_collection import ModelTestCostUnavailable
from gridcrew_persistence.model_budget import SqlModelBudgetLedger
from gridcrew_persistence.model_budget_models import ModelBudgetReservation, ModelBudgetTaskBinding
from gridcrew_persistence.model_call_models import ModelCall, ModelCallStoredReceipt
from gridcrew_persistence.model_unsent_release import SqlClosedTaskUnsentReleases
from gridcrew_persistence.models import Task

from packages.py.persistence.tests.test_closed_task_test_costs import collector
from packages.py.persistence.tests.test_evaluation_closed_cost_factory import composed_memory_port


async def unsent(
    monkeypatch: pytest.MonkeyPatch, *, composed: bool = False
) -> tuple[Any, Any, Any, Any, Any]:
    if composed:
        f, sql, costs = await composed_memory_port(monkeypatch)
    else:
        f, sql, _, costs = await collector(monkeypatch)
    u = f.u
    u.call.state, u.call.attempt_count = "claimed", 1
    u.reservation.state, u.reservation.sent_at = "held", None
    u.attempt.state, u.attempt.sent_at = "claimed", None
    state = SimpleNamespace(receipt=None)
    for account in u.accounts:
        account.profile_key = "m3-acceptance-v1"
        account.bucket_key = {
            "total": "total",
            "daily": "daily:2001-01-02",
            "round": "round:original-synthetic-assignment",
            "task": f"task:{u.task.id}",
        }[account.kind]
    binding = SimpleNamespace(
        tenant_id=u.task.tenant_id,
        task_id=u.task.id,
        profile_key="m3-acceptance-v1",
        round_account_id=next(a.id for a in u.accounts if a.kind == "round"),
    )
    scalar, get = sql.scalar, sql.get

    async def selected(query: Any) -> Any:
        model = query.column_descriptions[0].get("entity")
        if model is ModelCall:
            return u.call
        if model is ModelBudgetReservation:
            return u.reservation
        if model is ModelCallStoredReceipt:
            return state.receipt
        return await scalar(query)

    async def original(model: Any, identity: Any) -> Any:
        if model is Task:
            return u.task
        if model is ModelBudgetTaskBinding:
            return binding
        return await get(model, identity)

    monkeypatch.setattr(sql, "scalar", selected)
    monkeypatch.setattr(sql, "get", original)
    admission = SimpleNamespace(
        verify_operation=AsyncMock(side_effect=AuthorizationDenied("retired execution"))
    )
    verifier = SqlClosedTaskUnsentReleases(costs._authorization, costs._tasks, u.collector)
    if composed:
        ledger = costs._ledger
        monkeypatch.setattr(ledger._admission, "verify_operation", admission.verify_operation)
    else:
        ledger = SqlModelBudgetLedger(
            cast(Any, sql), cast(Any, admission), unsent_releases=verifier
        )
    costs._ledger, costs._release_unsent = ledger, True
    state.binding, state.admission = binding, admission
    return f, sql, ledger, costs, state


@pytest.mark.parametrize("composed", [False, True])
async def test_closed_unsent_refund_survives_retirement_and_calendar_change_without_new_send(
    monkeypatch: pytest.MonkeyPatch,
    composed: bool,
) -> None:
    f, sql, ledger, costs, state = await unsent(monkeypatch, composed=composed)
    before = len(f.u.evidence), sql.run.close_status, sql.run.closed_at
    result = await costs.collect(f.u.collector, f.u.task.id)
    assert result.closure_recorded and result.released == 1
    assert (result.calculated, result.retained, result.legacy) == (0, 0, 0)
    assert f.u.reservation.state == "released" and f.u.reservation.sent_at is None
    assert all(a.held_amount == a.settled_amount == 0 for a in f.u.accounts)
    assert len(sql.settlements) == 1 and sql.settlements[0].kind == "unsent_release"
    assert sql.settlements[0].amount == 0 and sql.settlements[0].evidence_id is None
    assert before == (len(f.u.evidence), sql.run.close_status, sql.run.closed_at)
    state.admission.verify_operation.assert_not_called()
    revision = f.u.reservation.revision
    assert await costs.collect(f.u.collector, f.u.task.id) == result
    assert len(sql.settlements) == 1 and f.u.reservation.revision == revision
    with pytest.raises(AuthorizationDenied, match="retired execution"):
        await ledger.mark_sending(
            f.u.task.tenant_id, f.u.operation.operation_id, f.u.operation.request_hash
        )
    assert f.u.reservation.sent_at is None


@pytest.mark.parametrize(
    "fault",
    [
        "open",
        "revoked",
        "cross_tenant",
        "task_scope",
        "preparation",
        "attempt_sent",
        "attempt_unknown",
        "receipt",
        "call_unknown",
        "round",
        "task_account",
        "calendar",
        "binding_tenant",
        "pending",
        "reservation_sent",
    ],
)
async def test_incomplete_or_inconsistent_sources_cannot_release_funds(
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    f, sql, ledger, _, state = await unsent(monkeypatch)
    u = f.u
    if fault == "open":
        sql.run.close_status = None
    elif fault == "revoked":
        monkeypatch.setattr(
            u.authorization, "authorize", AsyncMock(side_effect=AuthorizationDenied("revoked"))
        )
    elif fault == "cross_tenant":
        u.operation.tenant_id = uuid4()
    elif fault == "task_scope":
        u.task.workspace_id = uuid4()
    elif fault == "preparation":
        u.operation.result_digest = "f" * 64
    elif fault == "attempt_sent":
        u.attempt.sent_at = datetime.now(UTC)
    elif fault == "attempt_unknown":
        u.attempt.state = "unknown"
    elif fault == "receipt":
        state.receipt = object()
    elif fault == "call_unknown":
        u.call.state = "unknown"
    elif fault == "round":
        state.binding.round_account_id = uuid4()
    elif fault == "task_account":
        next(a for a in u.accounts if a.kind == "task").bucket_key = f"task:{uuid4()}"
    elif fault == "calendar":
        next(a for a in u.accounts if a.kind == "daily").bucket_key = "daily:unknown"
    elif fault == "binding_tenant":
        state.binding.tenant_id = uuid4()
    elif fault == "pending":
        u.reservation.state = "pending"
    else:
        u.reservation.sent_at = datetime.now(UTC)
    amounts = deepcopy([(a.held_amount, a.settled_amount) for a in u.accounts])
    with pytest.raises((InvalidMutation, AuthorizationDenied, ModelTestCostUnavailable)):
        await ledger.release_unsent(
            u.task.tenant_id, u.operation.operation_id, u.operation.request_hash
        )
    assert not sql.settlements
    assert [(a.held_amount, a.settled_amount) for a in u.accounts] == amounts


async def test_release_verification_is_not_used_for_reservation_or_send_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, _, ledger, _, state = await unsent(monkeypatch)
    verifier = ledger._unsent_releases
    assert verifier is not None
    verify = AsyncMock(side_effect=AssertionError("refund verifier cannot authorize sending"))
    monkeypatch.setattr(verifier, "verify", verify)
    with pytest.raises(AuthorizationDenied, match="retired execution"):
        await ledger.reserve(
            f.u.task.tenant_id,
            f.u.operation.operation_id,
            f.u.operation.request_hash,
            f.u.reservation.amount,
        )
    with pytest.raises(AuthorizationDenied, match="retired execution"):
        await ledger.mark_sending(
            f.u.task.tenant_id, f.u.operation.operation_id, f.u.operation.request_hash
        )
    verify.assert_not_called()
    assert state.admission.verify_operation.await_count == 2
