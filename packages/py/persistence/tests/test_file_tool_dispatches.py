"""Actual source/IAM/admission/dispatch/Gateway; explicit SQL/native/storage doubles.

These do not demonstrate PostgreSQL triggers, a running Temporal service or Evidence
publication. File quantities below are computed by the production Gateway from bytes.
"""

import asyncio
from dataclasses import replace
from typing import cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ArtifactService,
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
)
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.task_file_tools import (
    FileToolDispatch,
    FileToolDispatchPending,
    FileToolRequest,
)
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentNestedToolRequest,
    TaskAgentStepRequest,
)
from gridcrew_domain.assembly import AssetKind
from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.capability_attempts import SqlCapabilityAttempts
from gridcrew_persistence.capability_result_models import ToolCallResult
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.file_tool_dispatches import SqlFileToolDispatches
from gridcrew_persistence.models import ActivityOperation, AuditEvent, OutboxEvent
from gridcrew_tool_gateway.platform_tools import (
    FILE_TOOL_BINDING,
    PlatformToolError,
    TaskFileInspectionGateway,
    platform_bindings,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_capability_calls import CallFixture, call_fixture


async def setup(
    monkeypatch: pytest.MonkeyPatch, *, nested: bool = False
) -> tuple[CallFixture, FileToolRequest, SqlFileToolDispatches, TaskFileInspectionGateway]:
    f = await call_fixture(monkeypatch, tool=not nested)
    store, data = f.f, f.f.f.d
    attempts = SqlCapabilityAttempts(
        cast(async_sessionmaker[AsyncSession], store), store.writer, store, f.nested
    )
    request: FileToolRequest = store.request
    if nested:
        await store.writer.register(store.request)
        await attempts.admit(store.request)
        request = TaskAgentNestedToolRequest(parent=store.request, tool=data.tool)
    binding = next(b for b in platform_bindings() if b.binding_id == FILE_TOOL_BINDING)
    authority = SqlFileToolDispatches(
        cast(async_sessionmaker[AsyncSession], store), f.checks, attempts, store, binding
    )

    async def bounded(
        subject: object, identity: UUID, version: int, *, max_bytes: int
    ) -> ArtifactDownload:
        value = cast(ArtifactDownload, await data.download(subject, identity, version))
        assert len(value.content) <= max_bytes
        return value

    data.artifacts.download_bounded = AsyncMock(side_effect=bounded)
    return (
        f,
        request,
        authority,
        TaskFileInspectionGateway(authority, cast(ArtifactService, data.artifacts)),
    )


@pytest.mark.parametrize("nested", [False, True])
async def test_only_one_dispatch_per_native_attempt_reads_actual_bytes(
    monkeypatch: pytest.MonkeyPatch, nested: bool
) -> None:
    f, request, _, gateway = await setup(monkeypatch, nested=nested)
    before = f.f.f.task.version, f.f.f.task.input_digest
    result = await gateway.execute(request)
    records = f.f.rows[FileToolDispatchRecord]
    assert len(records) == 1 and len(f.f.rows[ToolCallAttempt]) == 1
    assert result.output.artifact == result.dispatch.document.parameters.artifact
    assert result.output.size_bytes == result.dispatch.document.parameters.expected_size_bytes
    data = cast(
        ArtifactDownload,
        await f.f.f.d.download(
            None, result.output.artifact.artifact_id, result.output.artifact.artifact_version
        ),
    )
    assert result.output.character_count == len(data.content.decode("utf-8"))
    assert result.output.line_count == max(1, len(data.content.decode("utf-8").splitlines()))
    f.f.f.d.artifacts.download_bounded.assert_awaited_once()
    assert (f.f.f.task.version, f.f.f.task.input_digest) == before
    assert all(op.state == "claimed" for op in f.f.rows[ActivityOperation])
    assert not f.f.rows.get(ToolCallResult)
    assert str(result.dispatch.owner_token) not in repr(result.dispatch)
    assert str(result.dispatch.owner_token) not in str(records[0].body)
    assert str(result.dispatch.owner_token) not in str(
        [r.after_summary for r in f.f.rows[AuditEvent]]
    )
    with pytest.raises(FileToolDispatchPending):
        await gateway.execute(request)
    assert len(f.f.rows[FileToolDispatchRecord]) == 1
    f.f.f.d.artifacts.download_bounded.assert_awaited_once()


async def test_cancellation_keeps_dispatch_and_cannot_resend_same_native_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, _, gateway = await setup(monkeypatch)
    started = asyncio.Event()
    never = asyncio.Event()
    original = f.f.f.d.artifacts.download_bounded.side_effect

    async def suspended(*args: object, **kwargs: object) -> object:
        started.set()
        await never.wait()
        return await original(*args, **kwargs)

    f.f.f.d.artifacts.download_bounded.side_effect = suspended
    running = asyncio.create_task(gateway.execute(request))
    await asyncio.wait_for(started.wait(), timeout=5)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert len(f.f.rows[FileToolDispatchRecord]) == 1
    with pytest.raises(FileToolDispatchPending):
        await gateway.execute(request)
    # A separately verified native retry spends a second admission for a safe read.
    f.f.native_number = 2
    f.f.f.d.artifacts.download_bounded.side_effect = original
    result = await gateway.execute(request)
    assert result.dispatch.document.native_attempt.attempt == 2
    assert len(f.f.rows[FileToolDispatchRecord]) == len(f.f.rows[ToolCallAttempt]) == 2
    assert f.f.rows[ActivityOperation][0].attempt_count == 2


async def test_dispatch_and_audit_failure_roll_back_before_file_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, _, gateway = await setup(monkeypatch)
    add = f.f.add

    def fail_after_dispatch(row: object) -> None:
        if isinstance(row, AuditEvent) and f.f.rows.get(FileToolDispatchRecord):
            raise RuntimeError("synthetic.dispatch.audit.failure")
        add(row)

    monkeypatch.setattr(f.f, "add", fail_after_dispatch)
    with pytest.raises(RuntimeError, match=r"dispatch\.audit"):
        await gateway.execute(request)
    assert not f.f.rows.get(FileToolDispatchRecord)
    assert len(f.f.rows[ToolCallAttempt]) == 1
    f.f.f.d.artifacts.download_bounded.assert_not_awaited()
    # Admission alone did not dispatch: the same native attempt can claim after rollback.
    monkeypatch.setattr(f.f, "add", add)
    await gateway.execute(request)
    assert len(f.f.rows[ToolCallAttempt]) == 1 and len(f.f.rows[FileToolDispatchRecord]) == 1


@pytest.mark.parametrize(
    "change", ["permission", "native", "counter", "checksum", "token", "parameters"]
)
async def test_changes_after_committed_claim_cannot_reach_file_bytes(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f, request, authority, gateway = await setup(monkeypatch)
    claim = authority.claim

    async def changing(value: FileToolRequest) -> FileToolDispatch:
        dispatch = await claim(value)
        if change == "permission":
            f.f.f.original_grants = (f.f.f.original_policy,)
        elif change == "native":
            f.f.native_number = 2
        elif change == "counter":
            f.f.rows[ActivityOperation][0].attempt_count = 2
        elif change == "checksum":
            f.f.rows[FileToolDispatchRecord][0].checksum = "f" * 64
        elif change == "token":
            dispatch = replace(dispatch, owner_token=uuid4())
        else:
            dispatch = replace(
                dispatch,
                document=dispatch.document.model_copy(update={"parameter_checksum": "f" * 64}),
            )
        return dispatch

    monkeypatch.setattr(authority, "claim", changing)
    with pytest.raises(
        (AuthorizationDenied, InvalidMutation, IdempotencyConflict, PlatformToolError)
    ):
        await gateway.execute(request)
    assert len(f.f.rows[FileToolDispatchRecord]) == 1
    f.f.f.d.artifacts.download_bounded.assert_not_awaited()


async def test_bad_actual_file_bytes_leave_a_dispatch_without_inventing_a_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, _, gateway = await setup(monkeypatch)
    original = f.f.f.d.artifacts.download_bounded.side_effect

    async def corrupt(*args: object, **kwargs: object) -> object:
        return replace(await original(*args, **kwargs), content=b"changed")

    f.f.f.d.artifacts.download_bounded.side_effect = corrupt
    with pytest.raises(PlatformToolError, match="content_mismatch"):
        await gateway.execute(request)
    assert len(f.f.rows[FileToolDispatchRecord]) == 1 and not f.f.rows.get(ToolCallResult)
    with pytest.raises(FileToolDispatchPending):
        await gateway.execute(request)
    f.f.f.d.artifacts.download_bounded.assert_awaited_once()


async def test_skill_itself_is_not_a_file_tool_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    f, _, authority, _ = await setup(monkeypatch, nested=True)
    with pytest.raises(InvalidMutation, match="direct Tool"):
        await authority.claim(f.f.request)
    assert not f.f.rows.get(ToolCallAttempt) and not f.f.rows.get(FileToolDispatchRecord)


async def test_other_tool_binding_cannot_use_file_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    f = await call_fixture(monkeypatch, tool=True, document=True)
    store = f.f
    attempts = SqlCapabilityAttempts(
        cast(async_sessionmaker[AsyncSession], store), store.writer, store, f.nested
    )
    binding = next(b for b in platform_bindings() if b.binding_id == FILE_TOOL_BINDING)
    authority = SqlFileToolDispatches(
        cast(async_sessionmaker[AsyncSession], store), f.checks, attempts, store, binding
    )
    with pytest.raises(InvalidMutation, match="exact local"):
        await authority.claim(store.request)
    assert not store.rows.get(ToolCallAttempt) and not store.rows.get(FileToolDispatchRecord)
    assert binding.kind == AssetKind.TOOL
    assert not store.rows.get(AuditEvent) and not store.rows.get(OutboxEvent)


async def test_old_dispatch_is_fenced_when_a_new_native_attempt_is_admitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, authority, _ = await setup(monkeypatch)
    old = await authority.claim(request)
    f.f.native_number = 2
    await authority.claim(request)
    with pytest.raises(IdempotencyConflict, match="current original"):
        await authority.validate(old)
    f.f.f.d.artifacts.download_bounded.assert_not_awaited()


async def test_last_native_probe_cannot_hide_permission_revocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, authority, _ = await setup(monkeypatch)
    dispatch = await authority.claim(request)
    original = f.f.native_attempt

    async def revoke(
        binding: ModelExecutionBinding, step: TaskAgentStepRequest
    ) -> TaskAgentNativeAttempt:
        value = await original(binding, step)
        f.f.f.original_grants = (f.f.f.original_policy,)
        return value

    monkeypatch.setattr(f.f, "native_attempt", revoke)
    with pytest.raises(AuthorizationDenied):
        await authority.validate(dispatch)
    f.f.f.d.artifacts.download_bounded.assert_not_awaited()
