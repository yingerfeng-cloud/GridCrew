"""Actual capture/authority code over declared SQL, IAM, native and transport ports."""

import copy
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceConflict
from gridcrew_application.artifacts import ArtifactService
from gridcrew_contracts.cognition import CognitiveStepResult, ModelInvocationReference
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent_cognition import (
    COGNITION_OPERATION,
    TaskAgentCognition,
    TaskAgentNativeAttempt,
    cognition_operation_id,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from gridcrew_persistence.model_call_authority import SqlModelCallAuthority
from gridcrew_persistence.models import ActivityOperation
from gridcrew_persistence.task_agent_cognition import (
    SqlTaskAgentCognitionJournal,
    read_cognition_document,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture
from tests.fixtures.m3_model_repairs import RepairFixture


class JournalFixture(CognitiveInvocationFixture):
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        self.cognition_rows: dict[UUID, ActivityOperation] = {}
        self.actual_attempt = 1
        self.actual_activity = "cognition-original"
        self.native_return_calls = 0
        self.native_return_change: str | None = None
        self.fail_flush = False
        self.capture_exports = 0
        self.revoke_after_export = False
        self.grant = replace(self.grant, model_policy_reference=self.prepared.request.policy)
        self.forbidden_target = AsyncMock(
            side_effect=AssertionError("capture cannot select target")
        )
        self.authority = SqlModelCallAuthority(
            cast(SqlTaskModelBudgetAdmission, self),
            cast(ArtifactService, self.d.artifacts),
            self.producer._execution,
            SimpleNamespace(verify_export=self.capture_export),
            SimpleNamespace(verify_targets=self.forbidden_target),
            self.proof,
            (self.prepared.request.output_contract,),
        )
        self.return_journal = SqlTaskAgentCognitionJournal(
            cast(async_sessionmaker[AsyncSession], self), self.authority, self
        )

    async def capture_export(self, *_args: object) -> None:
        self.capture_exports += 1
        if self.revoke_after_export:
            self.deny_original = True

    async def native_attempt(
        self, binding: ModelExecutionBinding, request: ModelCallRequest
    ) -> TaskAgentNativeAttempt:
        self.native_return_calls += 1
        if self.native_return_change == "cancel":
            raise ModelExecutionProofRejected("synthetic.cancelled")
        if self.native_return_change == "second_cancel" and self.native_return_calls == 2:
            raise ModelExecutionProofRejected("synthetic.cancelled")
        if self.native_return_change == "binding":
            binding = binding.model_copy(update={"run_id": "different-physical-run"})
        return TaskAgentNativeAttempt(
            binding=binding,
            activity_id=self.actual_activity,
            attempt=self.actual_attempt,
            request_checksum="a" * 64
            if self.native_return_change == "request"
            else (payload_checksum(request.model_dump(mode="json"))),
        )

    async def scalar(self, query: Any) -> object:
        if query.column_descriptions[0].get("entity") is ActivityOperation:
            rows = [self.operation, *self.plan_reads.values(), *self.cognition_rows.values()]
            for clause in query._where_criteria:
                key = getattr(clause.left, "key", None)
                if key is not None and hasattr(clause.right, "value"):
                    rows = [row for row in rows if getattr(row, key) == clause.right.value]
            assert len(rows) <= 1, "The explicit software SQL query must not be ambiguous"
            return rows[0] if rows else None
        return await super().scalar(query)

    def add(self, row: Any) -> None:
        if isinstance(row, ActivityOperation) and row.operation_type == COGNITION_OPERATION:
            self.cognition_rows[row.operation_id] = row
        else:
            super().add(row)

    async def flush(self) -> None:
        if self.fail_flush:
            raise RuntimeError("synthetic-private-storage-failure")
        await super().flush()

    @asynccontextmanager
    async def begin(self) -> AsyncIterator["JournalFixture"]:
        before = self.cognition_rows.copy()
        try:
            async with super().begin():
                yield self
        except BaseException:
            self.cognition_rows = before
            raise

    @property
    def semantic(self) -> ModelCallInputs:
        return ModelCallInputs.model_validate(
            self.prepared.request.model_dump(
                exclude={"call_key", "request_hash", "budget_reservation_id"}
            )
        )

    async def save(
        self,
        result: CognitiveStepResult,
        request: ModelCallInputs | ModelCallRequest | None = None,
    ) -> None:
        await self.return_journal.record(
            request or self.semantic,
            self.prepared.request,
            result,
            activity_id=self.actual_activity,
            activity_attempt=self.actual_attempt,
        )


class RepairJournalFixture(RepairFixture, JournalFixture):
    """Actual finite repair graph and journal over the same declared SQL port."""


@pytest.fixture
async def f(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[JournalFixture]:
    value = JournalFixture(monkeypatch)
    try:
        yield value
    finally:
        await value.http.aclose()


def unknown(
    f: JournalFixture, *, reason: str = "model.reconciliation_required"
) -> CognitiveStepResult:
    return CognitiveStepResult(
        invocation=ModelInvocationReference(
            call_id=f.call.id,
            request_hash=f.prepared.request.request_hash,
            state="unknown",
            reason_code=reason,
        )
    )


async def test_real_graph_return_is_saved_once_and_full_funded_wire_is_preserved(
    f: JournalFixture,
) -> None:
    result = await BoundedCognitiveRuntime(f.gateway, f.producer).run(f.prepared.request)
    before = (f.posts, f.call.state, f.call.attempt_count, len(f.evidence), len(f.audit))
    await f.save(result, f.prepared.request)
    row = next(iter(f.cognition_rows.values()))
    original = copy.deepcopy(row.external_receipt)
    doc = read_cognition_document(row, f.task)
    assert isinstance(doc.request, ModelCallRequest)
    assert doc.request == doc.funded_request == f.prepared.request
    assert doc.result == result and result.decision is not None
    await f.save(result, f.prepared.request)
    assert len(f.cognition_rows) == 1 and row.external_receipt == original
    assert f.native_return_calls == 4 and f.capture_exports >= 4
    assert before == (f.posts, f.call.state, f.call.attempt_count, len(f.evidence), len(f.audit))
    f.forbidden_target.assert_not_awaited()


@pytest.mark.parametrize("state", ["registered", "claimed", "sending", "unknown", "received"])
async def test_actual_return_is_not_rebuilt_from_or_equalled_to_later_call_state(
    f: JournalFixture,
    state: str,
) -> None:
    result = unknown(f)
    f.call.state = state
    before = (f.posts, f.call.attempt_count, len(f.receipts), len(f.evidence))
    await f.save(result)
    doc = read_cognition_document(next(iter(f.cognition_rows.values())), f.task)
    assert doc.result == result and doc.request == f.semantic
    assert before == (f.posts, f.call.attempt_count, len(f.receipts), len(f.evidence))
    f.forbidden_target.assert_not_awaited()


@pytest.mark.parametrize("state", ["busy", "unknown", "failed"])
async def test_every_typed_non_candidate_return_is_kept_without_inventing_a_decision(
    f: JournalFixture,
    state: str,
) -> None:
    # An explicit runtime-model port supplies the compact fact. This is a writer
    # boundary test, not supplier/receipt semantics or live SQL evidence.
    invocation = ModelInvocationReference.model_validate(
        {
            "call_id": f.call.id,
            "request_hash": f.prepared.request.request_hash,
            "state": state,
            "receipt_id": uuid4() if state == "failed" else None,
            "reason_code": "model.synthetic_fact",
        }
    )
    invoke = AsyncMock(return_value=invocation)
    runtime = BoundedCognitiveRuntime(SimpleNamespace(invoke=invoke), f.producer)
    result = await runtime.run(f.prepared.request)
    await f.save(result)
    assert read_cognition_document(next(iter(f.cognition_rows.values())), f.task).result == result
    assert result.decision is None and f.posts == 0


async def test_distinct_native_retry_attempts_keep_distinct_originals_even_if_call_progresses(
    f: JournalFixture,
) -> None:
    first = unknown(f)
    await f.save(first)
    first_row = next(iter(f.cognition_rows.values()))
    before = copy.deepcopy(first_row.external_receipt)
    f.actual_attempt = 2
    second = await BoundedCognitiveRuntime(f.gateway, f.producer).run(f.prepared.request)
    await f.save(second)
    assert len(f.cognition_rows) == 2 and f.posts == 1
    assert first_row.external_receipt == before
    docs = [read_cognition_document(row, f.task) for row in f.cognition_rows.values()]
    assert {doc.activity_attempt for doc in docs} == {1, 2}
    assert {doc.result.invocation.state for doc in docs} == {"unknown", "candidate"}


async def test_same_attempt_changed_complete_return_conflicts_without_overwriting(
    f: JournalFixture,
) -> None:
    await f.save(unknown(f))
    before = copy.deepcopy(next(iter(f.cognition_rows.values())).external_receipt)
    with pytest.raises(ResourceConflict, match="different original"):
        await f.save(unknown(f, reason="model.different_observation"))
    assert next(iter(f.cognition_rows.values())).external_receipt == before


@pytest.mark.parametrize("change", ["actor", "correlation", "deadline", "funded_reservation"])
async def test_complete_wire_differences_reject_before_creating_an_original(
    f: JournalFixture,
    change: str,
) -> None:
    request: ModelCallInputs | ModelCallRequest = f.semantic
    if change in {"actor", "correlation"}:
        context = request.context.model_copy(
            update={"actor_principal_id" if change == "actor" else "correlation_id": (uuid4())}
        )
        request = request.model_copy(update={"context": context})
    elif change == "deadline":
        request = request.model_copy(update={"deadline": request.deadline + timedelta(seconds=1)})
    else:
        request = f.prepared.request.model_copy(update={"budget_reservation_id": uuid4()})
    with pytest.raises(ValueError):
        await f.save(unknown(f), request)
    assert not f.cognition_rows and f.posts == 0


@pytest.mark.parametrize("change", ["binding", "request", "cancel", "second_cancel"])
async def test_native_binding_or_mid_capture_cancel_cannot_commit(
    f: JournalFixture,
    change: str,
) -> None:
    f.native_return_change = change
    with pytest.raises((InvalidMutation, ModelExecutionProofRejected)):
        await f.save(unknown(f))
    assert not f.cognition_rows


@pytest.mark.parametrize("change", ["attempt", "activity"])
async def test_caller_cannot_supply_another_sdk_attempt_or_activity_identity(
    f: JournalFixture,
    change: str,
) -> None:
    with pytest.raises(InvalidMutation, match="actual native attempt"):
        await f.return_journal.record(
            f.semantic,
            f.prepared.request,
            unknown(f),
            activity_id="other" if change == "activity" else f.actual_activity,
            activity_attempt=2 if change == "attempt" else f.actual_attempt,
        )
    assert not f.cognition_rows


@pytest.mark.parametrize("change", ["revoked", "revoked_during", "flush", "generation", "closed"])
async def test_current_iam_and_sql_native_fences_roll_back_new_rows(
    f: JournalFixture,
    change: str,
) -> None:
    f.deny_original = change == "revoked"
    f.revoke_after_export = change == "revoked_during"
    f.fail_flush = change == "flush"
    if change == "generation":
        f.chain.current_generation += 1
    if change == "closed":
        f.run.closed_at = datetime.now(UTC)
    with pytest.raises((AuthorizationDenied, InvalidMutation, RuntimeError)):
        await f.save(unknown(f))
    assert not f.cognition_rows and f.posts == 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("result_digest", "f" * 64),
        ("request_hash", "f" * 64),
        ("attempt_count", 2),
        ("completed_run_id", "other"),
        ("target_id", UUID(int=1)),
        ("state", "outcome_unknown"),
    ],
)
async def test_read_helper_rejects_corrupt_row_metadata(
    f: JournalFixture,
    field: str,
    value: object,
) -> None:
    await f.save(unknown(f))
    row = next(iter(f.cognition_rows.values()))
    setattr(row, field, value)
    with pytest.raises(ResourceConflict, match="metadata differs"):
        read_cognition_document(row, f.task)


async def test_missing_or_different_funded_call_cannot_be_recorded(f: JournalFixture) -> None:
    value = unknown(f)
    value = value.model_copy(
        update={"invocation": value.invocation.model_copy(update={"call_id": uuid4()})}
    )
    with pytest.raises(ResourceConflict, match="funded model call"):
        await f.save(value)
    assert not f.cognition_rows


async def test_operation_identity_distinguishes_physical_run_and_sdk_attempt(
    f: JournalFixture,
) -> None:
    await f.save(unknown(f))
    doc = read_cognition_document(next(iter(f.cognition_rows.values())), f.task)
    assert doc.operation_id != cognition_operation_id(
        f.task.tenant_id, f.task.id, doc.binding, doc.activity_id, 2
    )
    assert doc.operation_id != cognition_operation_id(
        f.task.tenant_id,
        f.task.id,
        doc.binding.model_copy(update={"run_id": "next-run"}),
        doc.activity_id,
        1,
    )
    with pytest.raises(ValueError):
        TaskAgentCognition.model_validate(
            doc.model_copy(update={"activity_attempt": True}).model_dump()
        )


@pytest.mark.parametrize("outcome", ["checked", "invalid", "unknown", "busy"])
async def test_actual_repair_outcomes_keep_exact_invalid_source_without_another_exchange(
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    f = RepairJournalFixture(monkeypatch)
    if outcome == "invalid":
        f.repaired_text = "{}"
    elif outcome == "unknown":
        f.repair_error = httpx.ReadTimeout("synthetic repair timeout")
    try:
        if outcome == "busy":
            initial = await f.gateway.invoke(f.prepared.request)
            source = await f.producer.validate(f.prepared.request, initial)
            prepared = await f.store.prepare_repair(f.prepared.request, initial, source)
            assert prepared is not None and prepared.claim is not None
        result = await f.runtime.run(f.prepared.request)
        repair_source = result.invocation.repair_source
        assert repair_source is not None and repair_source.result == "invalid"
        before = (f.posts, f.call.attempt_count, len(f.evidence), len(f.receipts))
        await f.save(result)
        doc = read_cognition_document(next(iter(f.cognition_rows.values())), f.task)
        assert doc.result == result and doc.result.invocation.repair_source == repair_source
        if outcome in {"unknown", "busy"}:
            assert result.invocation.state == outcome and result.decision is None
        else:
            assert result.decision is not None
            assert result.decision.result == (
                "checked_candidate" if outcome == "checked" else "invalid"
            )
        assert before == (f.posts, f.call.attempt_count, len(f.evidence), len(f.receipts))
        f.forbidden_target.assert_not_awaited()
    finally:
        await f.http.aclose()
