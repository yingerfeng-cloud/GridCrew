"""Actual Skill/Tool/M1 publication composition; SQL/native/storage remain explicit doubles."""

import asyncio
import time
from collections import Counter
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_contracts.capability_results import CAPABILITY_RESULT_KIND, CapabilityResultDocument
from gridcrew_contracts.file_tool_authorizations import FILE_TOOL_AUTHORIZATION_KIND
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.platform_skills import (
    FILE_SKILL_BINDING,
    FileInspectionInput,
    FileVerificationOutput,
)
from gridcrew_contracts.task_agent import (
    TaskAgentNestedToolRequest,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.file_skill_results import SqlFileSkillResults
from gridcrew_persistence.models import ArtifactEvidenceLink, AuditEvent, Evidence, OutboxEvent
from gridcrew_tool_gateway.platform_tools import platform_bindings
from gridcrew_worker_tool.file_skill_execution import TaskFileSkillExecutor
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_file_results import FileResultFixture, file_result_fixture


async def setup(
    monkeypatch: pytest.MonkeyPatch, *, timeout_seconds: int | None = None
) -> tuple[FileResultFixture, TaskAgentStepRequest, SqlFileSkillResults, TaskFileSkillExecutor]:
    f = await file_result_fixture(monkeypatch, nested=True, timeout_seconds=timeout_seconds)
    assert isinstance(f.request, TaskAgentNestedToolRequest)
    request = f.request.parent
    skills = SqlFileSkillResults(
        cast(async_sessionmaker[AsyncSession], f.f.f),
        f.f.checks,
        f.attempts,
        f.f.f,
        f.f.f.f.authorization,
        f.f.f.f.collector,
        f.artifacts,
        f.outputs,
        next(b for b in platform_bindings() if b.binding_id == FILE_SKILL_BINDING),
    )
    return f, request, skills, TaskFileSkillExecutor(skills, f.gateway, f.publisher)


async def test_file_skill_uses_one_real_child_then_publishes_its_independent_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, _, executor = await setup(monkeypatch)
    result = await executor.execute(request)
    rows = f.f.f.rows
    doc = CapabilityResultDocument.model_validate(rows[SkillRunResult][0].body)
    child = CapabilityResultDocument.model_validate(rows[ToolCallResult][0].body)
    assert doc.kind == "skill_run" and child.kind == "tool_call"
    assert doc.child_result_ids == (rows[ToolCallResult][0].id,)
    assert doc.native_attempt == child.native_attempt
    assert doc.output.artifact_id != child.output.artifact_id
    assert len(rows[SkillAttempt]) == len(rows[ToolCallAttempt]) == 1
    assert len(rows[ArtifactEvidenceLink]) == len(f.store.uploads) == 2
    assert Counter(row.source_kind for row in rows[Evidence]) == {
        CAPABILITY_RESULT_KIND: 2,
        FILE_TOOL_AUTHORIZATION_KIND: 1,
    }
    value = await f.outputs.read_result(request, result)
    assert isinstance(value, FileVerificationOutput) and value.result == "verified"
    checked = await f.f.checks.check(request)
    assert isinstance(checked.parameters, FileInspectionInput)
    assert (value.artifact, value.size_bytes) == (
        checked.parameters.artifact,
        checked.parameters.expected_size_bytes,
    )
    assert len([r for r in f.blobs.reads if r[0].startswith("input/")]) == 1


async def test_completed_skill_is_reused_under_current_native_retry_without_new_admissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, _, executor = await setup(monkeypatch)
    first = await executor.execute(request)
    before = len(f.f.f.rows[AuditEvent]), len(f.f.f.rows[OutboxEvent]), len(f.blobs.reads)
    f.f.f.native_number = 2
    assert await executor.execute(request) == first
    assert len(f.f.f.rows[SkillAttempt]) == len(f.f.f.rows[ToolCallAttempt]) == 1
    assert (len(f.f.f.rows[AuditEvent]), len(f.f.f.rows[OutboxEvent])) == before[:2]
    assert len(f.store.uploads) == 2


async def test_file_tool_step_cannot_impersonate_file_skill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, _, executor = await setup(monkeypatch)
    changed = request.model_copy(
        update={"step": request.step.model_copy(update={"capability": f.f.f.f.d.tool})}
    )
    with pytest.raises(InvalidMutation, match="one actual nested Tool"):
        await executor.execute(changed)
    assert not f.f.f.rows.get(ToolCallAttempt) and not f.f.f.rows.get(SkillRunResult)
    assert not f.store.uploads


async def test_skill_capture_retry_reuses_original_fact_and_rejects_forged_child_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, skills, _ = await setup(monkeypatch)
    child = await f.gateway.execute_and_publish(await skills.prepare(request), f.publisher)
    first = await skills.capture(request, child)
    before = len(f.f.f.rows[AuditEvent]), len(f.f.f.rows[OutboxEvent])
    assert await skills.capture(request, child) == first
    assert (len(f.f.f.rows[AuditEvent]), len(f.f.f.rows[OutboxEvent])) == before
    assert len(f.store.uploads) == 2
    with pytest.raises(InvalidMutation):
        await skills.capture(request, child.model_copy(update={"evidence_checksum": "f" * 64}))
    with pytest.raises(IdempotencyConflict, match="different concrete child"):
        await skills.capture(request, child.model_copy(update={"execution_id": uuid4()}))


async def test_retry_after_tool_completion_reuses_child_and_preserves_both_native_identities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, skills, executor = await setup(monkeypatch)
    nested = await skills.prepare(request)
    child = await f.gateway.execute_and_publish(nested, f.publisher)
    assert not f.f.f.rows.get(SkillRunResult)
    f.f.f.native_number = 2
    result = await executor.execute(request)
    skill_doc = CapabilityResultDocument.model_validate(f.f.f.rows[SkillRunResult][0].body)
    tool_doc = CapabilityResultDocument.model_validate(f.f.f.rows[ToolCallResult][0].body)
    assert result.capability == request.step.capability
    assert skill_doc.native_attempt.attempt == 2 and tool_doc.native_attempt.attempt == 1
    assert skill_doc.child_result_ids == (child.execution_id,)
    assert len(f.f.f.rows[SkillAttempt]) == 2 and len(f.f.f.rows[ToolCallAttempt]) == 1
    assert len([r for r in f.blobs.reads if r[0].startswith("input/")]) == 1


@pytest.mark.parametrize("model", [SkillRunResult, AuditEvent, OutboxEvent])
async def test_skill_publication_failure_cannot_lose_real_tool_fact_or_create_partial_skill_graph(
    monkeypatch: pytest.MonkeyPatch, model: type[object]
) -> None:
    f, request, skills, executor = await setup(monkeypatch)
    nested = await skills.prepare(request)
    child = await f.gateway.execute_and_publish(nested, f.publisher)
    f.f.f.fail_on = model
    with pytest.raises(RuntimeError, match=r"synthetic\.transaction"):
        await skills.capture(request, child)
    assert len(f.f.f.rows[ToolCallResult]) == len(f.f.f.rows[ArtifactEvidenceLink]) == 1
    assert not f.f.f.rows.get(SkillRunResult)
    assert Counter(row.source_kind for row in f.f.f.rows[Evidence]) == {
        CAPABILITY_RESULT_KIND: 1,
        FILE_TOOL_AUTHORIZATION_KIND: 1,
    }
    f.f.f.fail_on = None
    f.f.f.native_number = 2
    await executor.execute(request)
    assert len(f.f.f.rows[ToolCallResult]) == len(f.f.f.rows[SkillRunResult]) == 1
    assert len(f.f.f.rows[SkillAttempt]) == 2 and len(f.f.f.rows[ToolCallAttempt]) == 1


@pytest.mark.parametrize("change", ["id", "step", "evidence", "checksum", "count"])
async def test_skill_cannot_consume_caller_forged_child_receipt(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f, request, skills, _ = await setup(monkeypatch)
    nested = await skills.prepare(request)
    child = await f.gateway.execute_and_publish(nested, f.publisher)
    changes: dict[str, dict[str, object]] = {
        "id": {"execution_id": uuid4()},
        "step": {"step_key": "other"},
        "evidence": {"evidence_id": uuid4()},
        "checksum": {"evidence_checksum": "f" * 64},
        "count": {"tool_operations": 0},
    }
    with pytest.raises((InvalidMutation, ValueError)):
        await skills.capture(request, child.model_copy(update=changes[change]))
    assert not f.f.f.rows.get(SkillRunResult)
    assert len(f.f.f.rows[ToolCallResult]) == 1


async def test_cancel_after_tool_completion_keeps_tool_fact_and_prevents_skill_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, _, executor = await setup(monkeypatch)
    original = f.gateway.execute_and_publish

    async def cancel(*args: object) -> TaskAgentReceipt:
        value = await original(*args)  # type: ignore[arg-type]
        f.f.f.deny_native = True
        return value

    monkeypatch.setattr(f.gateway, "execute_and_publish", cancel)
    with pytest.raises(ModelExecutionProofRejected):
        await executor.execute(request)
    assert not f.f.f.rows.get(SkillRunResult) and len(f.f.f.rows[ToolCallResult]) == 1


async def test_actual_registry_timeout_bounds_whole_skill_and_preserves_completed_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, skills, executor = await setup(monkeypatch, timeout_seconds=2)
    assert await skills.execution_timeout(request) == 2
    never = asyncio.Event()

    async def suspend(request: TaskAgentStepRequest, child: TaskAgentReceipt) -> TaskAgentReceipt:
        await never.wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(skills, "capture", suspend)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(executor.execute(request), timeout=5)
    assert time.monotonic() - started < 4
    assert not f.f.f.rows.get(SkillRunResult) and len(f.f.f.rows[ToolCallResult]) == 1
    assert len(f.f.f.rows[ToolCallAttempt]) == 1


async def test_new_admitted_skill_attempt_fences_old_publication_after_output_upload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, skills, executor = await setup(monkeypatch)
    nested = await skills.prepare(request)
    child = await f.gateway.execute_and_publish(nested, f.publisher)
    original = skills._bytes
    changed = False

    async def advance(*args: object) -> None:
        nonlocal changed
        await original(*args)  # type: ignore[arg-type]
        if not changed:
            changed = True
            f.f.f.native_number = 2
            await f.attempts.admit(request)

    monkeypatch.setattr(skills, "_bytes", advance)
    with pytest.raises(IdempotencyConflict, match="current original"):
        await skills.capture(request, child)
    assert not f.f.f.rows.get(SkillRunResult) and len(f.f.f.rows[ToolCallResult]) == 1
    monkeypatch.setattr(skills, "_bytes", original)
    await executor.execute(request)
    assert len(f.f.f.rows[SkillAttempt]) == 2 and len(f.f.f.rows[ToolCallAttempt]) == 1


@pytest.mark.parametrize("change", ["permissions", "child_link", "skill_link", "skill_output"])
async def test_reused_skill_requires_current_authorization_and_complete_real_child_graph(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f, request, _, executor = await setup(monkeypatch)
    result = await executor.execute(request)
    if change == "permissions":
        f.f.f.f.original_grants = (f.f.f.f.original_policy,)
    elif change in {"child_link", "skill_link"}:
        index = 0 if change == "child_link" else 1
        f.f.f.rows[ArtifactEvidenceLink][index].status = "revoked"
    else:
        version = f.store.versions[result.output.artifact_id, result.output.artifact_version]
        f.blobs.data[version.object_key] = b"changed", "application/json"
    from gridcrew_application.artifacts import ArtifactStorageUnavailable

    with pytest.raises((AuthorizationDenied, InvalidMutation, ArtifactStorageUnavailable)):
        await executor.execute(request)
    assert len(f.f.f.rows[SkillAttempt]) == len(f.f.f.rows[ToolCallAttempt]) == 1
