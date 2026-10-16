"""Original Task record/compensation over actual software publication; no native database claim."""

from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceConflict,
)
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_contracts import RecordTaskResultInput
from gridcrew_persistence.models import (
    ActivityOperation,
    Artifact,
    ArtifactEvidenceLink,
    AuditEvent,
    CompensationReceipt,
    DigitalEmployee,
    Evidence,
    OutboxEvent,
    TaskDeliverable,
    WorkflowExecutionRun,
)

from tests.fixtures.m3_task_agent_controls import control_fixture


async def test_record_uses_committed_bytes_and_current_permission_without_reopening_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await control_fixture(monkeypatch)
    assert f.result is not None
    before = f.delivery.native.calls
    f.delivery.native.denied = True
    payload = RecordTaskResultInput(request=f.request, result=f.result)
    result = await f.store.record_result(payload, **f.identity)
    assert await f.store.record_result(payload, **f.identity) == result
    assert result.input_digest == f.delivery.request.decision.inputs.context.input_digest
    assert [e["state"] for e in f.events] == ["result_recorded"]
    assert f.delivery.native.calls == before


@pytest.mark.parametrize(
    "change",
    [
        "result",
        "run",
        "closed",
        "release",
        "employee",
        "actor",
        "scope",
        "primary",
        "operation",
        "evidence",
        "link",
        "creator",
        "bytes",
        "permission",
        "projection",
    ],
)
async def test_record_rejects_changed_original_identity_facts_bytes_or_current_authority(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = await control_fixture(monkeypatch)
    assert f.result is not None
    d, sql, inner = f.delivery, f.delivery.f.f.f, f.delivery.f.f.f.f
    result, request, identity = f.result, f.request, f.identity
    if change == "result":
        result = result.model_copy(update={"evidence_id": uuid4()})
    elif change == "run":
        identity["run_id"] = "foreign"
    elif change == "closed":
        inner.run.close_status = "completed"
    elif change == "release":
        inner.release.status = "disabled"
    elif change == "employee":
        sql.rows[DigitalEmployee][0].status = "disabled"
    elif change == "actor":
        sql.actor.status = "disabled"
    elif change == "scope":
        inner.task.organization_id = uuid4()
    elif change == "primary":
        inner.task.input_manifest = {
            **inner.task.input_manifest,
            "goal_input": {
                **cast(dict[str, object], inner.task.input_manifest["goal_input"]),
                "checksum": "f" * 64,
            },
        }
    elif change == "operation":
        next(
            o for o in sql.rows[ActivityOperation] if o.operation_type == "agent_delivery"
        ).target_id = uuid4()
    elif change == "evidence":
        next(e for e in sql.rows[Evidence] if e.id == result.evidence_id).checksum = "f" * 64
    elif change == "link":
        next(
            e for e in sql.rows[ArtifactEvidenceLink] if e.evidence_id == result.evidence_id
        ).status = "revoked"
    elif change == "creator":
        sql.rows[Artifact][0].created_by = uuid4()
    elif change == "bytes":
        version = d.f.store.versions[result.output_artifact_id, result.output_artifact_version]
        d.f.blobs.data[version.object_key] = b"{}", "application/json"
    elif change == "permission":
        inner.original_grants = ()
    else:
        request = request.model_copy(update={"projection_sequence": None})
    with pytest.raises(
        (AuthorizationDenied, InvalidMutation, ResourceConflict, ArtifactStorageUnavailable)
    ):
        await f.store.record_result(
            RecordTaskResultInput(request=request, result=result), **identity
        )
    assert not f.events


async def test_cancel_abandons_only_owned_final_artifact_and_replays_after_revocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await control_fixture(monkeypatch)
    assert f.result is not None
    sql, inner = f.delivery.f.f.f, f.delivery.f.f.f.f
    before = {
        m: len(sql.rows.get(m, [])) for m in (Evidence, ArtifactEvidenceLink, TaskDeliverable)
    }
    source_before = dict(f.delivery.f.store.artifacts)
    inner.release.status = sql.rows[DigitalEmployee][0].status = sql.actor.status = "disabled"
    inner.original_grants = ()
    result = await f.store.compensate_result(f.request, **f.identity)
    assert (
        result.outcome == "abandoned" and result.output_artifact_id == f.result.output_artifact_id
    )
    assert sql.rows[Artifact][0].status == "disabled" and sql.rows[Artifact][0].version == 2
    assert await f.store.compensate_result(f.request, **f.identity) == result
    await f.store.mark_pending(f.request, **f.identity)
    assert len(sql.rows[CompensationReceipt]) == 1 and sql.rows[Artifact][0].version == 2
    assert before == {m: len(sql.rows.get(m, [])) for m in before}
    assert source_before == f.delivery.f.store.artifacts
    assert [e["state"] for e in f.events] == ["compensated"]
    assert sql.rows[AuditEvent][-1].action == "task:agent_delivery_abandoned"
    assert sql.rows[OutboxEvent][-1].aggregate_id == f.request.task_id


@pytest.mark.parametrize("pending", [False, True])
async def test_absent_delivery_cleanup_fences_late_publication(
    monkeypatch: pytest.MonkeyPatch,
    pending: bool,
) -> None:
    f = await control_fixture(monkeypatch, publish=False)
    if pending:
        await f.store.mark_pending(f.request, **f.identity)
    else:
        result = await f.store.compensate_result(f.request, **f.identity)
        assert result.outcome == "no_delivery" and result.evidence_id is None
    from tests.fixtures.m3_task_delivery_publication import attach_publication

    with pytest.raises((InvalidMutation, ResourceConflict, IdempotencyConflict)):
        await attach_publication(f.delivery).deliver(f.delivery.request)
    assert not f.delivery.f.f.f.rows.get(TaskDeliverable)


@pytest.mark.parametrize("change", ["digest", "actor", "task", "action", "artifact"])
async def test_stale_pending_cannot_trust_corrupt_completed_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = await control_fixture(monkeypatch)
    await f.store.compensate_result(f.request, **f.identity)
    sql = f.delivery.f.f.f
    receipt = sql.rows[CompensationReceipt][0]
    if change == "digest":
        receipt.result_digest = "f" * 64
    elif change == "actor":
        receipt.performed_by = uuid4()
    elif change == "task":
        receipt.task_id = uuid4()
    elif change == "action":
        receipt.action = "other"
    else:
        sql.rows[Artifact][0].status = "active"
    with pytest.raises(ResourceConflict):
        await f.store.mark_pending(f.request, **f.identity)


async def test_pending_unknown_receipt_does_not_claim_successful_compensation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await control_fixture(monkeypatch)
    sql = f.delivery.f.f.f
    operation = next(o for o in sql.rows[ActivityOperation] if o.operation_type == "agent_delivery")
    operation.result_digest = "f" * 64
    await f.store.mark_pending(f.request, **f.identity)
    assert operation.state == "outcome_unknown"
    with pytest.raises(ResourceConflict):
        await f.store.compensate_result(f.request, **f.identity)
    assert not sql.rows.get(CompensationReceipt)


@pytest.mark.parametrize("pending", [False, True])
async def test_generic_prepare_time_cancel_routes_by_actual_assembled_release(
    monkeypatch: pytest.MonkeyPatch,
    pending: bool,
) -> None:
    from gridcrew_persistence.task_compensation import SqlTaskCompensationStore
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    f = await control_fixture(monkeypatch, publish=False)
    sql = f.delivery.f.f.f
    generic = SqlTaskCompensationStore(
        cast(async_sessionmaker[AsyncSession], sql), agent_controls=f.store
    )
    before = [o.operation_type for o in sql.rows.get(ActivityOperation, [])]
    if pending:
        await generic.mark_pending(f.request, **f.identity)
    else:
        assert (
            await generic.compensate_inspection(f.request, **f.identity)
        ).outcome == "no_delivery"
    assert [o.operation_type for o in sql.rows[ActivityOperation]] == [*before, "agent_delivery"]


@pytest.mark.parametrize("model", [CompensationReceipt, AuditEvent, OutboxEvent])
async def test_compensation_failure_rolls_back_owned_disable_receipt_and_audit(
    monkeypatch: pytest.MonkeyPatch,
    model: type[object],
) -> None:
    f = await control_fixture(monkeypatch)
    sql = f.delivery.f.f.f
    before = {m: len(rows) for m, rows in sql.rows.items()}
    sql.fail_on = model
    with pytest.raises(RuntimeError, match=r"synthetic\.transaction"):
        await f.store.compensate_result(f.request, **f.identity)
    assert before == {m: len(rows) for m, rows in sql.rows.items()}
    assert sql.rows[Artifact][0].status == "active" and sql.rows[Artifact][0].version == 1
    assert (
        next(o for o in sql.rows[ActivityOperation] if o.operation_type == "agent_delivery").state
        == "applied"
    )


@pytest.mark.parametrize("change", ["current_version", "published_run"])
async def test_cleanup_refuses_unowned_later_version_or_missing_original_run(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = await control_fixture(monkeypatch)
    sql = f.delivery.f.f.f
    if change == "current_version":
        sql.rows[Artifact][0].current_version = 2
    else:
        sql.rows[WorkflowExecutionRun][0].run_generation = 2
    with pytest.raises(ResourceConflict):
        await f.store.compensate_result(f.request, **f.identity)
    assert sql.rows[Artifact][0].status == "active" and not sql.rows.get(CompensationReceipt)
