"""Owned cancellation and atomic audit/receipt facts; SQL/IAM/blob/native are doubles."""

from typing import cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import (
    ArtifactService,
    AuthorizationService,
    InvalidMutation,
    ResourceConflict,
)
from gridcrew_contracts import ApprovalCommandMessage
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent_approval_cancellation import TaskAgentApprovalCancellation
from gridcrew_persistence.models import (
    ActivityOperation,
    Approval,
    ApprovalRound,
    AuditEvent,
    OutboxEvent,
)
from gridcrew_persistence.task_agent_approval_cancellation import OPERATION
from gridcrew_persistence.task_agent_controls import SqlTaskAgentControlStore
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_approval_cancellation import cancellation_fixture
from tests.fixtures.m3_approval_round import RoundAuthorization


async def test_actual_cancel_projection_is_atomic_idempotent_and_has_no_human_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, native = await cancellation_fixture(monkeypatch)
    before = len(f.decisions), len(f.command_receipts), f.blobs.reads, f.blobs.writes
    await f.close(native)
    row = f.rounds[f.frame.approval_id, 1]
    assert row.status_view == "cancelled"
    op = next(o for o in f.subject_operations.values() if o.operation_type == OPERATION)
    fact = TaskAgentApprovalCancellation.model_validate(op.external_receipt)
    assert fact.cancelled_at == native.time and fact.subject_digest == f.frame.subject_digest
    assert await f.get(AuditEvent, fact.audit_id) is not None
    assert await f.get(OutboxEvent, fact.event_id) is not None
    counts = len(f.subject_operations), len(f.usage_events)
    await f.close(native)
    assert counts == (len(f.subject_operations), len(f.usage_events))
    assert before == (len(f.decisions), len(f.command_receipts), f.blobs.reads, f.blobs.writes)


async def test_revocation_and_changed_risk_do_not_erase_a_real_owned_negative_fact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, native = await cancellation_fixture(monkeypatch)
    f.control_authorization.denied_action = "approval:decide"
    f.principals[f.manifest.execution_principal_id].status = "disabled"
    f.task.risk_level = "critical"
    await f.close(native)
    assert f.rounds[f.frame.approval_id, 1].status_view == "cancelled"
    assert not f.decisions


@pytest.mark.parametrize(
    "decision", ["approved", "rejected", "changes_requested", "conditionally_approved"]
)
async def test_cancellation_preserves_actual_human_winners_and_completed_receipts(
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
) -> None:
    f, native = await cancellation_fixture(monkeypatch)
    command = f.command(decision)
    await f.approval_store.decide(
        ApprovalCommandMessage(
            tenant_id=f.task.tenant_id,
            task_id=f.task.id,
            approval_id=f.frame.approval_id,
            command_id=command.command_id,
            round=1,
        ),
        workflow_id=f.frame.child_workflow_id,
        run_id="synthetic-child-run",
    )
    before = len(f.decisions), len(f.command_receipts), len(f.usage_events)
    native.denied = True
    await f.close(native)
    assert f.rounds[f.frame.approval_id, 1].status_view == decision
    assert before == (len(f.decisions), len(f.command_receipts), len(f.usage_events))
    assert not any(o.operation_type == OPERATION for o in f.subject_operations.values())


@pytest.mark.parametrize(
    "change", ["no_native", "denied", "subject", "child", "parent", "winner", "scope"]
)
async def test_missing_or_changed_native_and_subject_facts_cannot_close_a_round(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f, native = await cancellation_fixture(monkeypatch)
    row = f.rounds[f.frame.approval_id, 1]
    if change == "denied":
        native.denied = True
    elif change == "subject":
        row.subject_digest = "f" * 64
    elif change == "child":
        row.child_workflow_id = "another-child"
    elif change == "parent":
        f.chain.current_run_id = "another-parent"
    elif change == "winner":
        # A winner with a pending projection is inconsistent, never a cancellation grant.
        from gridcrew_persistence.models import ApprovalDecision

        f.decisions.append(
            ApprovalDecision(
                tenant_id=f.task.tenant_id,
                approval_id=f.frame.approval_id,
                round=1,
                command_id=uuid4(),
                decision="approved",
            )
        )
    elif change == "scope":
        f.task.workspace_id = uuid4()
    with pytest.raises(
        (InvalidMutation, ResourceConflict, ModelExecutionProofRejected, ValueError)
    ):
        await f.close(None if change == "no_native" else native)
    assert not any(o.operation_type == OPERATION for o in f.subject_operations.values())


@pytest.mark.parametrize("model", [ActivityOperation, AuditEvent, OutboxEvent])
async def test_cancel_fact_audit_and_outbox_share_the_original_rollback(
    monkeypatch: pytest.MonkeyPatch,
    model: type[object],
) -> None:
    f, native = await cancellation_fixture(monkeypatch)
    before = len(f.subject_operations), len(f.usage_events)
    f.fail_on = model
    with pytest.raises(RuntimeError, match=r"synthetic\.cancellation\.transaction"):
        await f.close(native)
    assert f.rounds[f.frame.approval_id, 1].status_view == "pending"
    assert before == (len(f.subject_operations), len(f.usage_events))


async def test_final_native_failure_rolls_back_the_cancelled_view_and_all_audit_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, native = await cancellation_fixture(monkeypatch)
    before = len(f.subject_operations), len(f.usage_events)
    native.fail_after = 2
    with pytest.raises(ModelExecutionProofRejected):
        await f.close(native)
    assert f.rounds[f.frame.approval_id, 1].status_view == "pending"
    assert before == (len(f.subject_operations), len(f.usage_events))


@pytest.mark.parametrize("change", ["receipt", "digest", "audit", "event", "orphan"])
async def test_cancel_retry_cannot_repair_a_corrupt_or_partial_fact_graph(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f, native = await cancellation_fixture(monkeypatch)
    await f.close(native)
    op = next(o for o in f.subject_operations.values() if o.operation_type == OPERATION)
    fact = TaskAgentApprovalCancellation.model_validate(op.external_receipt)
    if change == "receipt":
        assert op.external_receipt is not None
        op.external_receipt = {**op.external_receipt, "subject_digest": "f" * 64}
    elif change == "digest":
        op.result_digest = "f" * 64
    elif change == "audit":
        f.usage_events = [
            r for r in f.usage_events if not isinstance(r, AuditEvent) or r.id != fact.audit_id
        ]
    elif change == "event":
        f.usage_events = [
            r
            for r in f.usage_events
            if not isinstance(r, OutboxEvent) or r.event_id != fact.event_id
        ]
    else:
        del f.subject_operations[op.operation_id]
    counts = len(f.subject_operations), len(f.usage_events)
    with pytest.raises((ResourceConflict, ValueError)):
        await f.close(native)
    assert counts == (len(f.subject_operations), len(f.usage_events))


@pytest.mark.parametrize("failure", ["none", "native", "delivery_facts"])
async def test_original_task_compensation_transaction_covers_the_approval_projection(
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    f, native = await cancellation_fixture(monkeypatch)
    monkeypatch.setattr(
        "gridcrew_persistence.task_agent_controls._append_execution_event", AsyncMock()
    )
    store = SqlTaskAgentControlStore(
        cast(async_sessionmaker[AsyncSession], f),
        cast(AuthorizationService, RoundAuthorization(f)),
        cast(ArtifactService, f.d.artifacts),
        approval_cancellation=native,
    )
    identity = {
        "namespace": f.chain.namespace,
        "workflow_id": f.chain.workflow_id,
        "run_id": f.chain.current_run_id,
    }
    before = len(f.subject_operations), len(f.usage_events)
    if failure == "native":
        native.denied = True
    elif failure == "delivery_facts":
        monkeypatch.setattr(
            "gridcrew_persistence.task_agent_controls.delivered_facts",
            AsyncMock(side_effect=ResourceConflict("synthetic current delivery unknown")),
        )
    if failure == "none":
        first = await store.compensate_result(f.cleanup_request, **identity)
        assert (
            first.outcome == "no_delivery"
            and f.rounds[f.frame.approval_id, 1].status_view == "cancelled"
        )
        counts = len(f.subject_operations), len(f.usage_events), len(f.cleanup_receipts)
        assert await store.compensate_result(f.cleanup_request, **identity) == first
        assert counts == (len(f.subject_operations), len(f.usage_events), len(f.cleanup_receipts))
    else:
        with pytest.raises((ResourceConflict, ModelExecutionProofRejected)):
            await store.compensate_result(f.cleanup_request, **identity)
        assert f.rounds[f.frame.approval_id, 1].status_view == "pending"
        assert before == (len(f.subject_operations), len(f.usage_events))
        assert not getattr(f, "cleanup_receipts", {})


@pytest.mark.parametrize("change", ["task", "tenant", "kind", "action"])
async def test_current_query_never_adopts_other_tasks_tenants_or_original_file_approvals(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f, native = await cancellation_fixture(monkeypatch)
    approval = f.approvals[f.frame.approval_id]
    if change == "task":
        approval.task_id = uuid4()
    elif change == "tenant":
        approval.tenant_id = uuid4()
    elif change == "kind":
        approval.approval_type = "artifact_review"
    else:
        f.rounds[f.frame.approval_id, 1].target_action = "task:deliver_result"
    native.denied = True
    await f.close(native)
    assert f.rounds[f.frame.approval_id, 1].status_view == "pending" and native.calls == 0


async def test_excess_owned_rows_fail_closed_before_any_partial_cancellation_or_document_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, native = await cancellation_fixture(monkeypatch)
    for _ in range(64):
        approval = Approval(
            id=uuid4(), tenant_id=f.task.tenant_id, task_id=f.task.id, approval_type="agent_plan"
        )
        f.approvals[approval.id] = approval
        f.rounds[approval.id, 1] = ApprovalRound(
            tenant_id=f.task.tenant_id,
            approval_id=approval.id,
            round=1,
            target_action="task:execute_agent_plan",
            status_view="pending",
        )
    with pytest.raises(ResourceConflict, match="bounded native evidence"):
        await f.close(native)
    assert native.calls == 0
    assert all(r.status_view == "pending" for r in f.rounds.values())


async def test_native_guard_precedes_protected_preparation_document_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_persistence import task_agent_approval_cancellation as module
    from gridcrew_persistence.task_agent_approval_documents import load_approval_document

    f, native = await cancellation_fixture(monkeypatch)
    native.denied = True
    read = AsyncMock(wraps=load_approval_document)
    monkeypatch.setattr(module, "load_approval_document", read)
    with pytest.raises(ModelExecutionProofRejected):
        await f.close(native)
    read.assert_not_awaited()


async def test_changed_execution_principal_cannot_reassign_original_cancellation_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_persistence.models import Principal

    f, native = await cancellation_fixture(monkeypatch)
    other = uuid4()
    f.principals[other] = Principal(id=other, actor_type="service", status="active")
    f.task.input_manifest = {**f.task.input_manifest, "execution_principal_id": str(other)}
    with pytest.raises(ResourceConflict, match="differs from its exact subject"):
        await f.close(native)
    assert f.rounds[f.frame.approval_id, 1].status_view == "pending"
    assert not any(o.operation_type == OPERATION for o in f.subject_operations.values())


async def test_open_and_cancel_share_the_task_row_lock_before_round_creation_or_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_persistence.models import Task

    from tests.fixtures.m3_approval_cancellation import CancellationFixture, CancellationNative

    f = cast(CancellationFixture, await CancellationFixture.create(monkeypatch))
    original = f.scalar
    locks: list[bool] = []

    async def observe(query):  # type: ignore[no-untyped-def]
        if query.column_descriptions[0].get("entity") is Task:
            locks.append(query._for_update_arg is not None)
        return await original(query)

    monkeypatch.setattr(f, "scalar", observe)
    await f.open_round()
    assert locks[0] is True
    locks.clear()
    await f.close(CancellationNative(f))
    assert any(locks)
