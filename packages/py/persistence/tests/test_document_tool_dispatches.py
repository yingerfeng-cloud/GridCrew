"""Formal dispatch without HTTP: actual source/IAM/admission code, explicit SQL/native data."""

from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_application.task_document_tools import DocumentToolDispatchPending
from gridcrew_contracts.document_tool_dispatches import DocumentToolDispatchDocument
from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.document_tool_dispatch_models import DocumentToolDispatchRecord
from gridcrew_persistence.models import ActivityOperation, AuditEvent, OutboxEvent
from pydantic import ValidationError

from tests.fixtures.m3_document_calls import document_call_fixture, request_for


@pytest.mark.parametrize("nested", [False, True])
async def test_formal_document_dispatch_binds_actual_environment_target_and_one_native_attempt(
    monkeypatch: pytest.MonkeyPatch, nested: bool
) -> None:
    f, authority, target = await document_call_fixture(monkeypatch, nested=nested)
    request = request_for(f, nested)
    dispatch = await authority.claim(request)
    context = await authority.validate(dispatch)
    assert context.principal_id == dispatch.subject.principal_id
    assert dispatch.document.target_checksum == target.checksum
    assert dispatch.document.target.endpoint_allowlist == (target.origin,)
    assert dispatch.document.operation_key == f"task-document:{dispatch.document.operation_id}"
    assert len(f.f.rows[ToolCallAttempt]) == len(f.f.rows[DocumentToolDispatchRecord]) == 1
    assert str(dispatch.owner_token) not in repr(dispatch)
    assert str(dispatch.owner_token) not in str(f.f.rows[DocumentToolDispatchRecord][0].body)
    with pytest.raises(DocumentToolDispatchPending):
        await authority.claim(request)
    assert len(f.f.rows[ToolCallAttempt]) == len(f.f.rows[DocumentToolDispatchRecord]) == 1
    assert all(op.state == "claimed" for op in f.f.rows[ActivityOperation])


@pytest.mark.parametrize("change", ["permission", "native", "counter", "row", "owner", "catalog"])
async def test_changed_source_or_target_cannot_validate_committed_document_dispatch(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f, authority, _ = await document_call_fixture(monkeypatch)
    dispatch = await authority.claim(f.f.request)
    if change == "permission":
        f.f.f.original_grants = (f.f.f.original_policy,)
    elif change == "native":
        f.f.native_number = 2
    elif change == "counter":
        f.f.rows[ActivityOperation][0].attempt_count = 2
    elif change == "row":
        f.f.rows[DocumentToolDispatchRecord][0].checksum = "f" * 64
    elif change == "owner":
        dispatch = replace(dispatch, owner_token=uuid4())
    else:
        authority._targets = ConnectorTargetCatalog(())
    with pytest.raises((AuthorizationDenied, InvalidMutation, IdempotencyConflict)):
        await authority.validate(dispatch)


async def test_document_attempt_retry_counts_but_preserves_stable_service_operation_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, authority, _ = await document_call_fixture(monkeypatch)
    first = await authority.claim(f.f.request)
    f.f.native_number = 2
    second = await authority.claim(f.f.request)
    assert second.document.operation_key == first.document.operation_key
    assert second.document.attempt_id != first.document.attempt_id
    assert len(f.f.rows[ToolCallAttempt]) == len(f.f.rows[DocumentToolDispatchRecord]) == 2
    with pytest.raises(IdempotencyConflict):
        await authority.validate(first)


async def test_document_dispatch_audit_rollback_does_not_leave_a_dispatch_fact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, authority, _ = await document_call_fixture(monkeypatch)
    await f.f.writer.register(f.f.request)
    await authority._attempts.admit(f.f.request)
    before = len(f.f.rows[AuditEvent]), len(f.f.rows[OutboxEvent])
    f.f.fail_on = AuditEvent
    with pytest.raises(RuntimeError, match=r"synthetic\.transaction"):
        await authority.claim(f.f.request)
    assert not f.f.rows.get(DocumentToolDispatchRecord)
    assert (len(f.f.rows[AuditEvent]), len(f.f.rows[OutboxEvent])) == before
    f.f.fail_on = None
    await authority.claim(f.f.request)
    assert len(f.f.rows[ToolCallAttempt]) == 1


async def test_missing_target_is_refused_before_tool_registration_or_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, authority, _ = await document_call_fixture(monkeypatch)
    authority._targets = ConnectorTargetCatalog(())
    with pytest.raises(InvalidMutation, match="not currently enrolled"):
        await authority.claim(f.f.request)
    assert not f.f.rows.get(ToolCallAttempt) and not f.f.rows.get(DocumentToolDispatchRecord)


@pytest.mark.parametrize(
    "change", ["key", "connector", "environment", "target_sha", "timeout", "nil", "permission_flag"]
)
async def test_formal_dispatch_contract_rejects_forged_identity_target_or_permission_fields(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f, authority, _ = await document_call_fixture(monkeypatch)
    value = (await authority.claim(f.f.request)).document.model_dump(mode="json")
    if change == "key":
        value["operation_key"] = "caller.operation"
    elif change == "connector":
        value["connector"]["reference"]["kind"] = "tool"
    elif change == "environment":
        value["environment"]["kind"] = "tool"
    elif change == "target_sha":
        value["target_checksum"] = "f" * 64
    elif change == "timeout":
        value["timeout_seconds"] = 60
    elif change == "nil":
        value["actor_principal_id"] = str(UUID(int=0))
    else:
        value["approved"] = True
    with pytest.raises(ValidationError):
        DocumentToolDispatchDocument.model_validate(value)
