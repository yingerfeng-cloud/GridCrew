"""Software ports prove journal placement; real PG races are a separate integration gate."""

from typing import Any
from uuid import uuid4

import gridcrew_persistence.dispatch as dispatch_module
import pytest
from gridcrew_application import InvalidMutation
from gridcrew_persistence.evaluation_model_stop import (
    evaluation_model_provider_unavailable,
    evaluation_model_unknown,
)
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask, EvaluationRun
from gridcrew_persistence.model_calls import _locked_call
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.selectable import Exists

from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture
from tests.fixtures.m3_model_input_store import InputStoreFixture
from tests.fixtures.m3_model_observation_store import ObservationStoreFixture


def assigned_unknown(
    f: Any, monkeypatch: pytest.MonkeyPatch, *, unknown: bool, provider_unavailable: bool = False
) -> list[str]:
    """Explicit software association; it cannot establish SQL isolation or native authority."""
    scalar = f.scalar
    run = uuid4()
    events: list[str] = []

    async def query(statement: Any) -> object:
        entity = statement.column_descriptions[0].get("entity")
        if entity is EvaluationRun:
            assert statement._for_update_arg is not None
            assert "FOR UPDATE OF evaluation_runs" in str(
                statement.compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
            )
            events.append("run_lock")
            return run
        if entity is EvaluationCaseTask:
            events.append("assignment")
            return EvaluationCaseTask(tenant_id=f.call.tenant_id, run_id=run, task_id=f.task.id)
        if isinstance(next(iter(statement.selected_columns)), Exists):
            if "unavailable_case" in str(statement):
                events.append("provider_predicate")
                return provider_unavailable
            events.append("unknown_predicate")
            return unknown
        return await scalar(statement)

    monkeypatch.setattr(f, "scalar", query)
    return events


def test_dispatch_and_model_admission_share_one_explicit_unknown_predicate() -> None:
    assert dispatch_module._evaluation_unknown is evaluation_model_unknown  # type: ignore[attr-defined]
    query = str(evaluation_model_unknown(uuid4(), uuid4()))
    for expected in (
        "unknown_case.tenant_id",
        "unknown_case.run_id",
        "model_calls.state",
        "model_call_attempts.state",
    ):
        assert expected in query
    assert "model_call_attempts.tenant_id = model_calls.tenant_id" in query


def test_dispatch_and_model_admission_share_the_exact_permanent_http_failure_predicate() -> None:
    assert (
        dispatch_module._evaluation_provider_unavailable  # type: ignore[attr-defined]
        is evaluation_model_provider_unavailable
    )
    query = str(
        evaluation_model_provider_unavailable(uuid4(), uuid4()).compile(
            dialect=postgresql.dialect(),  # type: ignore[no-untyped-call]
            compile_kwargs={"literal_binds": True},
        )
    )
    for expected in (
        "unavailable_case.tenant_id",
        "unavailable_case.run_id",
        "model_calls.state = 'received'",
        "model_call_attempts.state = 'received'",
        "model_call_receipts.tenant_id = model_call_attempts.tenant_id",
        "model_call_receipts.call_id = model_call_attempts.call_id",
        "model_call_receipts.attempt_number = model_call_attempts.number",
        "permanent_dependency",
        "wire.http_response_error",
    ):
        assert expected in query


async def test_run_lock_precedes_operation_and_call_locks(monkeypatch: pytest.MonkeyPatch) -> None:
    f = ObservationStoreFixture(monkeypatch)
    events = assigned_unknown(f, monkeypatch, unknown=True)
    execute, scalar = f.execute, f.scalar

    async def advisory(*args: Any) -> None:
        events.append("operation_lock")
        await execute(*args)

    async def row(statement: Any) -> object:
        if (
            statement.column_descriptions[0].get("entity") is not EvaluationRun
            and statement._for_update_arg is not None
        ):
            events.append("call_lock")
        return await scalar(statement)

    monkeypatch.setattr(f, "execute", advisory)
    monkeypatch.setattr(f, "scalar", row)
    assert await _locked_call(f, f.call.tenant_id, f.call.id) is f.call  # type: ignore[arg-type]
    assert events == ["run_lock", "operation_lock", "call_lock"]


async def test_unknown_run_stops_new_claim_before_attempt_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    events = assigned_unknown(f, monkeypatch, unknown=True)
    try:
        with pytest.raises(InvalidMutation, match="Evaluation model sending stopped"):
            await f.journal.claim(
                f.call.tenant_id, f.call.id, target_key=f.prepared.target.target_key
            )
        assert f.call.state == "registered" and f.call.attempt_count == 0 and f.call.fence == 0
        assert events == ["run_lock", "assignment", "unknown_predicate"] and f.posts == 0
    finally:
        await f.http.aclose()


async def test_unknown_run_stops_already_claimed_send_before_budget_or_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = InputStoreFixture(monkeypatch)
    events = assigned_unknown(f, monkeypatch, unknown=True)
    with pytest.raises(InvalidMutation, match="Evaluation model sending stopped"):
        await f.journal.mark_sending(f.claim)
    assert f.call.state == f.attempt.state == "claimed"
    assert f.attempt.sent_at is None and f.reservation.sent_at is None
    assert f.__dict__["binding"] is None
    assert events == ["run_lock", "assignment", "unknown_predicate"]


async def test_clear_run_allows_new_claim_using_original_fence_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    events = assigned_unknown(f, monkeypatch, unknown=False)
    try:
        claim = await f.journal.claim(
            f.call.tenant_id, f.call.id, target_key=f.prepared.target.target_key
        )
        assert (
            claim is not None and claim.number == 1 and f.call.state == "claimed" and f.posts == 0
        )
        assert events == ["run_lock", "assignment", "unknown_predicate", "provider_predicate"]
    finally:
        await f.http.aclose()


async def test_permanent_provider_failure_stops_new_claim_without_sending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    events = assigned_unknown(f, monkeypatch, unknown=False, provider_unavailable=True)
    try:
        with pytest.raises(InvalidMutation, match="permanent provider failure"):
            await f.journal.claim(
                f.call.tenant_id, f.call.id, target_key=f.prepared.target.target_key
            )
        assert f.call.state == "registered" and f.call.attempt_count == 0 and f.call.fence == 0
        assert events == ["run_lock", "assignment", "unknown_predicate", "provider_predicate"]
        assert f.posts == 0
    finally:
        await f.http.aclose()


async def test_permanent_provider_failure_stops_claimed_send_before_budget_or_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = InputStoreFixture(monkeypatch)
    events = assigned_unknown(f, monkeypatch, unknown=False, provider_unavailable=True)
    with pytest.raises(InvalidMutation, match="permanent provider failure"):
        await f.journal.mark_sending(f.claim)
    assert f.call.state == f.attempt.state == "claimed"
    assert f.attempt.sent_at is None and f.reservation.sent_at is None
    assert f.__dict__["binding"] is None
    assert events == ["run_lock", "assignment", "unknown_predicate", "provider_predicate"]


async def test_late_receipt_is_recorded_without_unknown_send_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import cast

    from gridcrew_persistence.model_call_authority import SqlModelCallAuthority
    from gridcrew_persistence.model_calls import SqlModelCallJournal
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    f = ObservationStoreFixture(monkeypatch)
    receipt = await f.record()
    events = assigned_unknown(f, monkeypatch, unknown=True)
    f.call.state = f.attempt.state = "unknown"
    authority = SqlModelCallAuthority(
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        f.proof,
        (),
    )
    journal = SqlModelCallJournal(cast(async_sessionmaker[AsyncSession], f), authority)
    identity = await journal.append_receipt(f.call.tenant_id, f.call.id, receipt)
    assert (
        identity == f.receipts[0].id
        and f.call.state == "received"
        and f.reservation.state == "pending"
    )
    assert events == ["run_lock"]
