"""Actual input opening transaction; plan bytes/native/IAM/storage ports are explicit doubles."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceConflict
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_persistence.models import (
    AuditEvent,
    InputRequest,
    InputRevision,
    OutboxEvent,
    Principal,
)

from tests.fixtures.m3_task_input_opening import InputOpeningFixture


async def test_opener_uses_original_round_identity_exact_schema_and_one_atomic_audit_outbox() -> (
    None
):
    f = await InputOpeningFixture().initialize("expected_size_bytes")
    result = await f.opener.open(f.open_request)
    assert result == f.open_request.opened_input()
    row = f.rows[InputRequest][0]
    assert row.schema == f.schema.model_dump(mode="json")
    assert row.assignee_principal_id == f.task.requester_principal_id
    assert row.baseline_input_digest == f.task.input_digest and row.close_reason is None
    assert f.native_checks == 2 and f.plan_source.native is None
    assert len(f.rows[AuditEvent]) == len(f.rows[OutboxEvent]) == 1
    assert not f.rows.get(InputRevision)
    assert "arguments_json" not in str(row.schema) and "synthetic-private" not in str(row.schema)
    assert "schema_checksum" in f.rows[OutboxEvent][0].payload["result"]
    before = {kind: len(rows) for kind, rows in f.rows.items()}
    assert await f.opener.open(f.open_request) == result
    assert {kind: len(rows) for kind, rows in f.rows.items()} == before


@pytest.mark.parametrize(
    "change",
    [
        "plan",
        "assignee",
        "manifest",
        "actor",
        "inactive_human",
        "execution_permission",
        "human_permission",
        "expired",
        "unbounded_deadline",
        "native_before",
        "native_after",
        "baseline",
        "existing_schema",
        "pending_other",
    ],
)
async def test_invalid_or_revoked_opening_cannot_create_or_replace_input_facts(change: str) -> None:
    f = await InputOpeningFixture().initialize("expected_size_bytes")
    request = f.open_request
    if change == "plan":
        request = request.model_copy(update={"plan_checksum": "f" * 64})
    elif change == "assignee":
        request = request.model_copy(update={"assignee_principal_id": uuid4()})
    elif change == "manifest":
        f.task.input_manifest = {**f.task.input_manifest, "employee_id": str(uuid4())}
    elif change == "actor":
        f.rows[Principal][-1].actor_type = "human"
    elif change == "inactive_human":
        f.rows[Principal][0].status = "disabled"
    elif change in {"execution_permission", "human_permission"}:
        f.denied_action = (
            "execution:operate" if change == "execution_permission" else "task:provide_input"
        )
    elif change in {"expired", "unbounded_deadline"}:
        deadline = datetime.now(UTC) + (
            timedelta(seconds=-1) if change == "expired" else timedelta(days=2)
        )
        request = request.model_copy(update={"deadline_at": deadline})
    elif change in {"native_before", "native_after"}:
        f.deny_native_at = 1 if change == "native_before" else 2
    elif change == "baseline":
        f.task.input_digest = "f" * 64
    elif change == "existing_schema":
        await f.opener.open(request)
        f.rows[InputRequest][0].schema = {"unsupported": True}
    else:
        f.rows[InputRequest].append(
            InputRequest(
                id=uuid4(),
                tenant_id=f.task.tenant_id,
                task_id=f.task.id,
                round=2,
                close_reason=None,
            )
        )
    f.open_request = (
        request  # native double observes the changed frame; producer still rechecks facts.
    )
    before = {kind: len(rows) for kind, rows in f.rows.items()}
    with pytest.raises(
        (AuthorizationDenied, InvalidMutation, ResourceConflict, ModelExecutionProofRejected)
    ):
        await f.opener.open(request)
    assert {kind: len(rows) for kind, rows in f.rows.items()} == before


@pytest.mark.parametrize("failure", [InputRequest, AuditEvent, OutboxEvent])
async def test_opening_rolls_back_all_facts_on_transaction_failure(failure: type[object]) -> None:
    f = await InputOpeningFixture().initialize("expected_size_bytes")
    f.fail_on = failure
    before = {kind: len(rows) for kind, rows in f.rows.items()}
    with pytest.raises(RuntimeError, match="synthetic input transaction"):
        await f.opener.open(f.open_request)
    assert {kind: len(rows) for kind, rows in f.rows.items()} == before


async def test_lost_opening_response_reuses_original_fact_after_early_human_revision() -> None:
    f = await InputOpeningFixture().initialize("expected_size_bytes")
    original = await f.opener.open(f.open_request)
    row = f.rows[InputRequest][0]
    row.close_reason, row.closed_at = "provided", datetime.now(UTC)
    f.rows[InputRevision] = [
        InputRevision(
            tenant_id=f.task.tenant_id,
            id=uuid4(),
            task_id=f.task.id,
            request_id=row.id,
            round=1,
            revision=1,
            submitted_by=f.subject.principal_id,
            input_digest="f" * 64,
            values=f.values(expected_size_bytes=7).model_dump(mode="json"),
        )
    ]
    before = {kind: len(rows) for kind, rows in f.rows.items()}
    assert await f.opener.open(f.open_request) == original
    assert row.close_reason == "provided"
    assert {kind: len(rows) for kind, rows in f.rows.items()} == before
