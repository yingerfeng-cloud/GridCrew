"""FileV1 validation brackets semantics while actual file-read authorization stays current."""

from copy import deepcopy
from dataclasses import replace
from typing import Any

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    policy_checksum,
)
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.platform_skills import FILE_SKILL_BINDING
from gridcrew_contracts.task_agent import (
    TaskAgentNestedToolRequest,
    TaskAgentStep,
    TaskAgentStepRequest,
)
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.file_skill_results import SqlFileSkillResults
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader
from gridcrew_tool_gateway.platform_tools import platform_bindings
from gridcrew_worker_tool.file_skill_execution import TaskFileSkillExecutor

from tests.fixtures.m3_file_results import file_result_fixture


async def fixture(monkeypatch: pytest.MonkeyPatch) -> Any:
    f = await file_result_fixture(monkeypatch, nested=True, prepare_parent=False)
    await f.f.f.writer.register(f.f.f.request)
    await f.attempts.admit(f.f.f.request)
    return f, await f.dispatches.claim(f.request)


async def dependent_fixture(monkeypatch: pytest.MonkeyPatch) -> Any:
    f = await file_result_fixture(monkeypatch, nested=True, prepare_parent=False, dependent=True)
    parent = f.f.f.request
    producer = TaskAgentStepRequest(
        decision=parent.decision,
        step=TaskAgentStep(step_key="first", capability=f.f.f.f.d.skill, tool_operations=1),
    )
    f.f.f.request = producer
    skills = SqlFileSkillResults(
        f.dispatches._sessions,
        f.f.checks,
        f.attempts,
        f.f.f,
        f.f.f.f.authorization,
        f.f.f.f.collector,
        f.artifacts,
        f.outputs,
        next(b for b in platform_bindings() if b.binding_id == FILE_SKILL_BINDING),
    )
    receipt = await TaskFileSkillExecutor(skills, f.gateway, f.publisher).execute(producer)
    parent = parent.model_copy(update={"dependencies": (receipt,)})
    f.f.f.request = parent
    f.request = TaskAgentNestedToolRequest(parent=parent, tool=f.f.f.f.d.tool)
    await f.f.f.writer.register(parent)
    await f.attempts.admit(parent)
    return f, await f.dispatches.claim(f.request), receipt


async def test_nested_file_v1_validation_rebuilds_two_sources_and_preserves_fact_and_byte_ports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, dispatch = await fixture(monkeypatch)
    source = f.f.f.writer._source
    original, project = source.read_execution, source.current_step
    full, projections = [], []

    async def read(request: Any) -> Any:
        full.append(request)
        return await original(request)

    async def current(*args: Any) -> Any:
        projections.append(args[0])
        return await project(*args)

    monkeypatch.setattr(source, "read_execution", read)
    monkeypatch.setattr(source, "current_step", current)
    body = deepcopy(f.f.f.rows[FileToolDispatchRecord][0].body)
    reads = list(f.blobs.reads)
    await f.dispatches.validate(dispatch)
    assert len(full) == 2 and len(projections) == 7
    assert f.f.f.rows[FileToolDispatchRecord][0].body == body
    assert f.blobs.reads == reads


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
        "source_reader",
    ],
)
async def test_file_v1_last_source_io_cannot_leave_a_stale_read_permission(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f, dispatch = await fixture(monkeypatch)
    source = f.f.f.writer._source
    original = source.read_execution
    calls = 0

    async def read(request: Any) -> Any:
        nonlocal calls
        result = await original(request)
        calls += 1
        if calls == 2:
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
            elif change == "source_reader":
                f.f.f.writer._source = object()
            else:
                pin = dispatch.document.parameters.artifact
                version = f.store.versions[pin.artifact_id, pin.artifact_version]
                f.store.versions[pin.artifact_id, pin.artifact_version] = (
                    replace(version, scan_status="infected")
                    if change == "scan"
                    else replace(version, checksum="0" * 64)
                )
        return result

    monkeypatch.setattr(source, "read_execution", read)
    reads = list(f.blobs.reads)
    with pytest.raises(
        (AuthorizationDenied, IdempotencyConflict, InvalidMutation, ModelExecutionProofRejected)
    ):
        await f.dispatches.validate(dispatch)
    assert calls == 2 and f.blobs.reads == reads


@pytest.mark.parametrize("action", ["artifact:download", "execution:operate"])
async def test_final_binding_io_is_followed_by_the_complete_current_action_fence(
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    f, dispatch = await fixture(monkeypatch)
    original = f.dispatches._check_binding
    calls = 0

    async def binding(checked: Any) -> None:
        nonlocal calls
        await original(checked)
        calls += 1
        if calls == 2:
            actor = f.f.f.f
            grants = []
            for grant in actor.original_grants:
                actions = tuple(a for a in grant.actions if a != action)
                grants.append(
                    replace(
                        grant,
                        actions=actions,
                        checksum=policy_checksum(
                            effect=grant.effect, actions=actions, conditions=grant.conditions
                        ),
                    )
                )
            actor.original_grants = tuple(grants)
            assert any("tool:read" in grant.actions for grant in actor.original_grants)
            assert all(action not in grant.actions for grant in actor.original_grants)

    monkeypatch.setattr(f.dispatches, "_check_binding", binding)
    reads = list(f.blobs.reads)
    with pytest.raises(AuthorizationDenied):
        await f.dispatches.validate(dispatch)
    assert calls == 2 and f.blobs.reads == reads


@pytest.mark.parametrize("quarantine", [False, True])
async def test_file_v1_foreign_dependency_source_uses_only_complete_reads(
    monkeypatch: pytest.MonkeyPatch,
    quarantine: bool,
) -> None:
    f, dispatch, receipt = await dependent_fixture(monkeypatch)
    source = f.f.f.writer._source
    foreign = SqlTaskAgentStepReader(
        source._sessions, source._decisions, source._native, source._previews
    )
    f.outputs._registrations = SqlCapabilityRegistrations(
        f.f.f.writer._sessions, foreign, f.f.f.writer._authorization
    )
    primary_full, foreign_full, graphs = 0, 0, 0
    primary_read, foreign_read = source.read_execution, foreign.read_execution
    original_graph = f.outputs._checked_read

    async def primary(request: Any) -> Any:
        nonlocal primary_full
        primary_full += 1
        return await primary_read(request)

    async def other(request: Any) -> Any:
        nonlocal foreign_full
        foreign_full += 1
        result = await foreign_read(request)
        if quarantine and foreign_full == 2:
            key = receipt.output.artifact_id, receipt.output.artifact_version
            f.store.versions[key] = replace(f.store.versions[key], scan_status="infected")
        return result

    async def graph(*args: Any, **kwargs: Any) -> Any:
        nonlocal graphs
        graphs += 1
        return await original_graph(*args, **kwargs)

    def no_projection(*args: Any) -> Any:
        raise AssertionError("Foreign FileV1 output sources must not enter a bracket")

    monkeypatch.setattr(source, "bracketed_read", no_projection)
    monkeypatch.setattr(source, "read_execution", primary)
    monkeypatch.setattr(foreign, "read_execution", other)
    monkeypatch.setattr(f.outputs, "_checked_read", graph)
    if quarantine:
        with pytest.raises(InvalidMutation):
            await f.dispatches.validate(dispatch)
        assert foreign_full == 2
    else:
        await f.dispatches.validate(dispatch)
        assert (primary_full, foreign_full, graphs) == (5, 4, 2)


async def test_file_v1_initial_source_io_cannot_switch_dependencies_to_a_foreign_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, dispatch, _ = await dependent_fixture(monkeypatch)
    source = f.f.f.writer._source
    f.outputs._registrations = SqlCapabilityRegistrations(
        f.f.f.writer._sessions, source, f.f.f.writer._authorization
    )
    original = source.read_execution
    full = 0

    async def read(request: Any) -> Any:
        nonlocal full
        result = await original(request)
        full += 1
        f.outputs._registrations._source = object()
        return result

    monkeypatch.setattr(source, "read_execution", read)
    with pytest.raises(InvalidMutation):
        await f.dispatches.validate(dispatch)
    assert full == 1


async def test_v1_projected_validation_matches_complete_path_with_fewer_full_rebuilds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, dispatch = await fixture(monkeypatch)
    reader = f.f.f.writer._source
    original_read = reader.read_execution
    original_dispatch = f.dispatches._validate_dispatch
    rebuilds, origins = [], []

    async def full(request: Any) -> Any:
        rebuilds.append(request)
        return await original_read(request)

    async def capture(*args: Any, **kwargs: Any) -> Any:
        result = await original_dispatch(*args, **kwargs)
        origins.append(result)
        return result

    monkeypatch.setattr(reader, "read_execution", full)
    monkeypatch.setattr(f.dispatches, "_validate_dispatch", capture)
    stored = deepcopy(f.f.f.rows[FileToolDispatchRecord][0].body)
    reads = list(f.blobs.reads)
    async with f.dispatches._sessions() as session, session.begin():
        await f.dispatches._read_lock(session, dispatch)
        checked = await f.dispatches._check(dispatch.request)
        await f.dispatches._validate_dispatch(session, dispatch, dispatch.request, checked)
    complete_count = len(rebuilds)
    expected = origins.pop()
    rebuilds.clear()
    await f.dispatches.validate(dispatch)
    assert origins == [expected]
    assert len(rebuilds) == 2 < complete_count
    assert f.f.f.rows[FileToolDispatchRecord][0].body == stored
    assert f.blobs.reads == reads
