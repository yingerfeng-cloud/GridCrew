"""Actual governed human disposition rejects stale authority and damaged proof graphs."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceConflict
from gridcrew_application.policy import Action
from gridcrew_contracts.task_publication_recovery import PUBLICATION_RESOLUTION_OPERATION
from gridcrew_persistence.models import ArtifactVersion, AuditEvent, Evidence, OutboxEvent

from tests.fixtures.m3_publication_recovery import recovery_fixture


@pytest.mark.parametrize("change", ["permission", "human", "identity"])
async def test_live_Update_rechecks_manual_governance_after_command_persistence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str
) -> None:
    r, transport = await recovery_fixture(monkeypatch, tmp_path)
    message = await r.command()
    before = len(r.f.base.evidence)
    if change == "permission":
        r.f.p.iam.denied.add(Action.TASK_RESOLVE_PUBLICATION.value)
    elif change == "human":
        r.f.base.principals[r.operator.principal_id].status = "disabled"
    else:
        r.f.p.iam.identities_denied.add(r.operator.principal_id)
    result = await r.lifecycle.accept(message, **r.identity, compensation_pending=True)
    assert result.phase == "rejected"
    assert len(r.f.base.evidence) == before
    assert not any(
        row.operation_type == PUBLICATION_RESOLUTION_OPERATION
        for row in r.f.base.subject_operations.values()
    )
    assert transport.phases == ["preview", "lookup", "write"]


@pytest.mark.parametrize(
    "change",
    [
        "pointer",
        "operation",
        "evidence",
        "evidence_scope",
        "evidence_profile",
        "evidence_time",
        "command_payload",
        "command_actor",
        "task_version",
        "accepted_receipt",
        "accepted_run",
        "frame",
        "human_approval",
        "source_version",
        "permission",
    ],
)
async def test_cleanup_requires_unchanged_accepted_disposition_and_current_human_authority(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str
) -> None:
    r, transport = await recovery_fixture(monkeypatch, tmp_path)
    message = await r.command()
    assert (
        await r.lifecycle.accept(message, **r.identity, compensation_pending=True)
    ).phase == "accepted"
    command = r.f.base.commands[message.command_id]
    root = next(
        row
        for row in r.f.base.subject_operations.values()
        if row.operation_type == "task_publication_write"
    )
    resolution = r.f.base.subject_operations[
        UUID(str((root.external_receipt or {})["resolution_operation_id"]))
    ]
    evidence = next(
        row
        for row in r.f.base.evidence.values()
        if row.source_kind == "task_publication_resolution_v1"
    )
    accepted = next(
        row
        for row in r.f.base.command_receipts
        if row.command_id == message.command_id and row.phase == "accepted"
    )
    if change == "pointer":
        root.external_receipt = {**(root.external_receipt or {}), "resolution_checksum": "1" * 64}
    elif change == "operation":
        resolution.state = "claimed"
    elif change == "evidence":
        evidence.checksum = "1" * 64
    elif change == "evidence_scope":
        evidence.workspace_id = uuid4()
    elif change == "evidence_profile":
        evidence.service_or_model_version = "foreign"
    elif change == "evidence_time":
        evidence.data_time = datetime.now(UTC)
    elif change == "command_payload":
        command.payload = {**command.payload, "reason": "changed"}
    elif change == "command_actor":
        command.actor_id = uuid4()
    elif change == "task_version":
        r.f.base.task.version += 1
    elif change == "accepted_receipt":
        accepted.phase = "persisted"
    elif change == "accepted_run":
        accepted.run_id = "foreign"
    elif change == "frame":
        root.result_digest = "1" * 64
    elif change == "human_approval":
        r.f.base.decisions[0].authorization_result = {"allowed": False}
    elif change == "source_version":
        source = r.f.request.decision.inputs.input_references[1]
        next(
            row
            for row in r.f.database.rows[ArtifactVersion]
            if row.artifact_id == source.artifact_id
        ).checksum = "1" * 64
    elif change == "permission":
        r.f.p.iam.denied.add(Action.TASK_RESOLVE_PUBLICATION.value)
    else:
        raise AssertionError(change)
    with pytest.raises((ResourceConflict, AuthorizationDenied, InvalidMutation, ValueError)):
        await r.controls.compensate_result(r.cleanup_request(), **r.identity)
    assert transport.phases == ["preview", "lookup", "write"]


@pytest.mark.parametrize("model", [Evidence, AuditEvent, OutboxEvent])
async def test_disposition_and_accepted_receipt_are_atomic_and_retry_is_idempotent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, model: type[object]
) -> None:
    r, transport = await recovery_fixture(monkeypatch, tmp_path)
    message = await r.command()
    counts = {m: len(rows) for m, rows in r.f.database.rows.items()}
    r.f.database.fail_on = model
    with pytest.raises(RuntimeError, match=r"synthetic\.preview\.transaction"):
        await r.lifecycle.accept(message, **r.identity, compensation_pending=True)
    assert {m: len(rows) for m, rows in r.f.database.rows.items()} == counts
    r.f.database.fail_on = None
    accepted = await r.lifecycle.accept(message, **r.identity, compensation_pending=True)
    assert accepted.phase == "accepted"
    assert await r.lifecycle.accept(message, **r.identity, compensation_pending=True) == accepted
    assert (
        len(
            [
                row
                for row in r.f.base.subject_operations.values()
                if row.operation_type == PUBLICATION_RESOLUTION_OPERATION
            ]
        )
        == 1
    )
    assert transport.phases == ["preview", "lookup", "write"]
