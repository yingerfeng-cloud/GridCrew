"""Actual V3 methods with explicit SQL/native/blob doubles; no real latency claim."""

from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_contracts.file_inspection_v3 import FILE_SKILL_BINDING_V3
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest
from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.file_skill_results_v3 import SqlFileSkillResultsV3
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_tool_gateway.file_inspection_v3 import file_inspection_v3_bindings
from gridcrew_worker_tool.file_skill_execution_v3 import TaskFileSkillExecutorV3

from tests.fixtures.m3_file_v3_results import file_result_fixture_v3


def skills_for(f: Any) -> SqlFileSkillResultsV3:
    return SqlFileSkillResultsV3(
        f.dispatches._sessions,
        f.f.checks,
        f.attempts,
        f.f.f,
        f.f.f.f.authorization,
        f.f.f.f.collector,
        f.artifacts,
        f.outputs,
        next(b for b in file_inspection_v3_bindings() if b.binding_id == FILE_SKILL_BINDING_V3),
    )


async def test_whole_v3_path_avoids_reconstructing_absent_results_or_timer_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_result_fixture_v3(monkeypatch)
    assert isinstance(f.request, TaskAgentNestedToolRequest)
    source, full = f.f.f.writer._source, []
    original = source.read_execution

    async def read(request: Any) -> Any:
        full.append(request)
        return await original(request)

    monkeypatch.setattr(source, "read_execution", read)
    skills = skills_for(f)
    request = f.f.f.request
    expected, _ = await skills._check(request)
    full.clear()
    assert await skills.execution_timeout(request) == expected.governance_timeout_seconds
    assert full == []
    result = await TaskFileSkillExecutorV3(skills, f.gateway, f.publisher).execute(request)
    assert result == await skills.reuse(request)
    # The committed capture receipt is returned directly. An explicit later reuse
    # still reconstructs and verifies its source rather than using a result cache.
    assert len(full) <= 34
    assert len(f.f.f.rows[ToolCallAttempt]) == 1
    assert await TaskFileSkillExecutorV3(skills, f.gateway, f.publisher).execute(request) == result
    assert len(f.f.f.rows[ToolCallAttempt]) == 1


@pytest.mark.parametrize("denied", [False, True])
async def test_missing_v3_result_checks_scope_without_loading_private_source(
    monkeypatch: pytest.MonkeyPatch, denied: bool
) -> None:
    f = await file_result_fixture_v3(monkeypatch)
    assert isinstance(f.request, TaskAgentNestedToolRequest)

    async def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("An absent result cannot need private source bytes")

    monkeypatch.setattr(f.f.f.writer._source, "read_execution", forbidden)
    if denied:
        f.f.f.f.original_grants = (f.f.f.f.original_policy,)
        with pytest.raises(AuthorizationDenied):
            await f.publisher.reuse(f.request)
    else:
        assert await f.publisher.reuse(f.request) is None
    assert f.blobs.reads == []


async def test_nested_v3_admission_seals_complete_proof_before_first_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_result_fixture_v3(monkeypatch)
    assert isinstance(f.request, TaskAgentNestedToolRequest)
    parent = f.f.f.request
    await f.f.f.writer.register(parent)
    await f.attempts.admit(parent)
    await f.f.checks._nested.register(f.request)
    source = f.f.f.writer._source
    original, bracket, add = source.read_execution, source.bracketed_read, f.f.f.add
    reads, scopes = [], []

    async def read(request: Any) -> Any:
        reads.append(request)
        return await original(request)

    @asynccontextmanager
    async def observe(*args: Any, **kwargs: Any) -> Any:
        async with bracket(*args, **kwargs) as scope:
            scopes.append(scope)
            yield scope

    def write(row: Any) -> None:
        if isinstance(row, ToolCallAttempt):
            assert len(reads) == 2 and scopes[-1].finished
        add(row)

    monkeypatch.setattr(source, "read_execution", read)
    monkeypatch.setattr(source, "bracketed_read", observe)
    monkeypatch.setattr(f.f.f, "add", write)
    first = await f.attempts.admit_nested(f.request)
    assert not first.existing and len(reads) == 2
    again = await f.attempts.admit_nested(f.request)
    assert again.existing and again.attempt_id == first.attempt_id
    assert len(reads) == 4 and len(f.f.f.rows[ToolCallAttempt]) == 1


@pytest.mark.parametrize("phase", ["admission", "reuse"])
@pytest.mark.parametrize(
    "change",
    [
        "native",
        "attempt",
        "generation",
        "iam",
        "selected",
        "registry",
        "scan",
        "checksum",
        "reader",
    ],
)
async def test_last_complete_v3_read_cannot_leave_stale_admission_or_result_authority(
    monkeypatch: pytest.MonkeyPatch, phase: str, change: str
) -> None:
    f = await file_result_fixture_v3(monkeypatch)
    assert isinstance(f.request, TaskAgentNestedToolRequest)
    parent = f.f.f.request
    await f.f.f.writer.register(parent)
    await f.attempts.admit(parent)
    if phase == "admission":
        await f.f.checks._nested.register(f.request)
    else:
        await f.gateway.execute_and_publish(f.request, f.publisher)
    source = f.f.f.writer._source
    original, reads = source.read_execution, []

    async def read(request: Any) -> Any:
        value = await original(request)
        reads.append(request)
        if len(reads) == 2:
            if change == "native":
                f.f.f.deny_native = True
            elif change == "attempt":
                f.f.f.native_number += 1
            elif change == "generation":
                f.f.f.f.chain.current_generation += 1
            elif change == "iam":
                f.f.f.f.original_grants = (f.f.f.f.original_policy,)
            elif change == "selected":
                f.f.permission.effect = "deny"
            elif change == "registry":
                f.f.f.f.d.status = "disabled"
            elif change == "reader":
                monkeypatch.setattr(f.f.f.writer, "_source", object())
            else:
                assert isinstance(f.request, TaskAgentNestedToolRequest)
                pin = f.request.parent.decision.inputs.input_references[1]
                version = f.store.versions[pin.artifact_id, pin.artifact_version]
                f.store.versions[pin.artifact_id, pin.artifact_version] = (
                    replace(version, scan_status="infected")
                    if change == "scan"
                    else replace(version, checksum="0" * 64)
                )
        return value

    monkeypatch.setattr(source, "read_execution", read)
    previous = len(f.f.f.rows.get(ToolCallAttempt, []))
    expected_errors = (
        AuthorizationDenied,
        IdempotencyConflict,
        InvalidMutation,
        ModelExecutionProofRejected,
    )
    if phase == "admission" and change in {"selected", "registry", "scan", "checksum"}:
        # Admission records a native attempt, never a parameter/file-read permit.
        # A late resource change must still stop the real dispatch before I/O.
        await f.attempts.admit_nested(f.request)
        assert len(reads) == 2
        with pytest.raises(expected_errors):
            await f.gateway.execute(f.request)
        assert not f.f.f.rows.get(FileToolDispatchRecord) and f.blobs.reads == []
        return
    with pytest.raises(expected_errors):
        if phase == "admission":
            await f.attempts.admit_nested(f.request)
        else:
            await f.publisher.reuse(f.request)
    assert len(reads) == 2 and len(f.f.f.rows.get(ToolCallAttempt, [])) == previous
