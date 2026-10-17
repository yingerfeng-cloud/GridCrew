"""Actual command/acceptance stores; explicit transactional SQL/IAM/source doubles."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceConflict,
)
from gridcrew_application.task_commands import REVIEW_CONTEXT_SCHEMA
from gridcrew_contracts import InputCommandMessage
from gridcrew_persistence.models import (
    AuditEvent,
    CommandReceipt,
    InputRevision,
    InputRevisionArtifact,
    OutboxEvent,
    TaskCommand,
    TemporalDispatchRecord,
    WorkflowExecutionChain,
)

from tests.fixtures.m3_task_input_values import InputValueFixture


async def submit(f: InputValueFixture, *, identity: UUID | None = None, **values: object) -> UUID:
    command_id = identity or uuid4()
    receipt = await f.service.submit_input_revision(
        f.subject,
        task_id=f.task.id,
        round=1,
        command_id=command_id,
        agent_values=f.values(**values),
        reason="Synthetic input supplement",
    )
    assert receipt.phase in {"persisted", "completed"}
    return command_id


async def accept(f: InputValueFixture, identity: UUID) -> Any:
    return await f.acceptance.accept(
        InputCommandMessage(
            tenant_id=f.task.tenant_id, task_id=f.task.id, command_id=identity, round=1
        ),
        workflow_id="same-task-workflow",
        run_id="physical-run-1",
    )


async def test_human_values_append_original_revision_and_receipt_without_task_mutation() -> None:
    f = await InputValueFixture().initialize("artifact", "expected_size_bytes")
    values: dict[str, Any] = {
        "artifact": f.artifact.model_dump(mode="json"),
        "expected_size_bytes": 7,
    }
    identity = await submit(f, **values)
    assert not f.rows.get(InputRevision)
    dispatch = f.rows[TemporalDispatchRecord][0]
    assert dispatch.kind == "update" and dispatch.payload["kind"] == "provide_input"
    assert "value_json" not in json.dumps(dispatch.payload)
    original_task = (f.task.input_manifest, f.task.input_digest, f.task.version)
    result = await accept(f, identity)
    assert result.phase == "completed" and result.input_revision is not None
    revision = f.rows[InputRevision][0]
    assert revision.values == f.values(**values).model_dump(mode="json")
    assert revision.input_digest != f.task.input_digest and f.request.close_reason == "provided"
    assert [(r.artifact_id, r.artifact_version) for r in f.rows[InputRevisionArtifact]] == [
        (f.artifact.artifact_id, f.artifact.artifact_version)
    ]
    assert [r.phase for r in f.rows[CommandReceipt]] == ["persisted", "accepted", "completed"]
    assert len(f.rows[AuditEvent]) == len(f.rows[OutboxEvent]) == 2
    assert (f.task.input_manifest, f.task.input_digest, f.task.version) == original_task
    assert "value_json" not in json.dumps(f.rows[OutboxEvent][-1].payload)
    assert f.rows[AuditEvent][-1].policy_versions == ["synthetic-policy:1"]
    before = {kind: len(rows) for kind, rows in f.rows.items()}
    repeated = await accept(f, identity)
    assert (repeated.phase, repeated.result_code, repeated.input_revision) == (
        result.phase,
        result.result_code,
        result.input_revision,
    )
    assert await submit(f, identity=identity, **values) == identity
    assert {kind: len(rows) for kind, rows in f.rows.items()} == before
    detail = await f.commands.list_input_requests(f.subject.tenant_id, f.task.id)
    assert detail[0].revisions[0].values == revision.values


async def test_same_command_cannot_change_its_values_or_schema_binding() -> None:
    f = await InputValueFixture().initialize("expected_size_bytes")
    identity = await submit(f, expected_size_bytes=7)
    with pytest.raises(IdempotencyConflict):
        await submit(f, identity=identity, expected_size_bytes=8)
    assert len(f.rows[TaskCommand]) == len(f.rows[CommandReceipt]) == 1


@pytest.mark.parametrize(
    "change",
    [
        "authorization",
        "late_authorization",
        "assignee",
        "value",
        "unsupported",
        "schema_race",
        "expired",
    ],
)
async def test_refused_submission_persists_no_command_receipt_revision_or_outbox(
    change: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await InputValueFixture().initialize("expected_size_bytes")
    value: object = 7
    if change == "authorization":
        f.denied = True
    elif change == "late_authorization":
        f.revoke_on = 2
    elif change == "assignee":
        f.request.assignee_principal_id = uuid4()
    elif change == "value":
        value = True
    elif change == "unsupported":
        f.service._input_values = None
    elif change == "expired":
        f.request.deadline_at = datetime.now(UTC) - timedelta(seconds=1)
    else:
        original = f.validator.validate

        async def race(*a: Any) -> Any:
            result = await original(*a)
            f.request.schema = {**f.request.schema, "input_revision": 2}
            return result

        monkeypatch.setattr(f.validator, "validate", race)
    with pytest.raises((AuthorizationDenied, InvalidMutation, ResourceConflict)):
        await submit(f, expected_size_bytes=value)
    assert not any(
        f.rows.get(kind) for kind in (TaskCommand, CommandReceipt, InputRevision, OutboxEvent)
    )


@pytest.mark.parametrize(
    "change",
    [
        "authorization",
        "late_authorization",
        "strict_value",
        "schema",
        "scope_after_io",
        "release_after_io",
        "source_permission",
    ],
)
async def test_native_acceptance_rechecks_current_authority_schema_and_values_before_revision(
    change: str,
) -> None:
    f = await InputValueFixture().initialize("artifact", "expected_size_bytes")
    identity = await submit(f, artifact=f.artifact.model_dump(mode="json"), expected_size_bytes=7)
    if change == "authorization":
        f.denied = True
    elif change == "late_authorization":
        f.revoke_on = f.authorizations + 2
    elif change == "strict_value":
        fields = f.rows[TaskCommand][0].payload["values"]["fields"]
        next(v for v in fields if v["parameter"] == "expected_size_bytes")["value_json"] = '"7"'
    elif change == "schema":
        f.request.schema = {**f.request.schema, "input_revision": 2}
    elif change in {"scope_after_io", "release_after_io"}:

        def move() -> None:
            if change == "scope_after_io":
                f.task.workspace_id = uuid4()
            else:
                f.task.employee_release_id = uuid4()

        f.refresh_hook = move
    else:
        f.d.artifacts.download.side_effect = AuthorizationDenied("synthetic source revoked")
    result = await accept(f, identity)
    assert result.phase == "rejected" and result.input_revision is None
    assert not f.rows.get(InputRevision) and not f.rows.get(InputRevisionArtifact)
    assert f.request.close_reason is None
    assert len(f.rows[OutboxEvent]) == len(f.rows[AuditEvent]) == 1


async def test_changed_physical_run_cannot_accept_an_old_pending_revision() -> None:
    f = await InputValueFixture().initialize("expected_size_bytes")
    identity = await submit(f, expected_size_bytes=7)

    def change_run() -> None:
        f.rows[WorkflowExecutionChain][0].current_run_id = "physical-run-2"

    f.refresh_hook = change_run
    with pytest.raises(ValueError, match="parent Task Run"):
        await accept(f, identity)
    assert not f.rows.get(InputRevision) and f.request.close_reason is None
    assert len(f.rows[CommandReceipt]) == 1


@pytest.mark.parametrize(
    "failure", [InputRevision, InputRevisionArtifact, CommandReceipt, AuditEvent, OutboxEvent]
)
async def test_partial_acceptance_rolls_back_all_revision_and_receipt_changes(
    failure: type[object],
) -> None:
    f = await InputValueFixture().initialize("artifact")
    identity = await submit(f, artifact=f.artifact.model_dump(mode="json"))
    before = {kind: len(rows) for kind, rows in f.rows.items()}
    f.fail_on = failure
    with pytest.raises(RuntimeError, match="synthetic input transaction"):
        await accept(f, identity)
    assert {kind: len(rows) for kind, rows in f.rows.items()} == before
    assert f.request.close_reason is None


async def test_m2_review_acceptance_keeps_v1_digest_and_does_not_use_the_new_validator() -> None:
    import hashlib

    f = await InputValueFixture().initialize("expected_size_bytes")
    f.request.schema = REVIEW_CONTEXT_SCHEMA
    f.service._input_values = None
    f.acceptance._input_values = None
    identity = uuid4()
    await f.service.submit_input_revision(
        f.subject,
        task_id=f.task.id,
        round=1,
        command_id=identity,
        review_context="  原复核说明  ",
        reason="Legacy input",
    )
    assert "input_request_checksum" not in f.rows[TaskCommand][0].payload
    result = await accept(f, identity)
    assert result.phase == "completed"
    body = {
        "schema_version": 1,
        "task_id": str(f.task.id),
        "round": 1,
        "revision": 1,
        "baseline_input_digest": f.task.input_digest,
        "values": {"review_context": "原复核说明"},
    }
    expected = hashlib.sha256(
        json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert f.rows[InputRevision][0].input_digest == expected
    assert not f.rows.get(InputRevisionArtifact)
