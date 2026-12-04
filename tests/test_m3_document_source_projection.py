"""Request-local semantic reuse retains native/current authority and both real output graphs."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.document_tool_dispatch_models import DocumentToolDispatchRecord
from gridcrew_persistence.models import ArtifactEvidenceLink
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader

from tests.fixtures.m3_document_validation import validation_fixture


def revoke(x: Any, change: str) -> None:
    if change == "native":
        x.f.f.deny_native = True
    elif change == "generation":
        x.f.f.f.chain.current_generation += 1
    elif change == "binding":
        x.f.f.f.chain.workflow_id += "-changed"
    elif change == "native_attempt":
        x.f.f.native_number += 1
    elif change == "iam":
        x.f.f.f.original_grants = (x.f.f.f.original_policy,)
    elif change == "selected":
        x.f.permission.effect = "deny"
    elif change == "link":
        x.f.f.rows[ArtifactEvidenceLink][0].status = "revoked"
    elif change == "quarantine":
        identity = x.out.result.output_artifact_id
        artifact, version, download = x.out.outputs[identity]
        x.out.outputs[identity] = (artifact, replace(version, scan_status="infected"), download)
    elif change == "registry":
        x.f.f.f.d.status = "disabled"
    elif change == "environment":
        environment = x.f.environments.get_version.return_value
        x.f.environments.get_version.return_value = replace(
            environment, object=replace(environment.object, status="disabled")
        )
    elif change == "source_reader":
        x.f.f.writer._source = object()
    else:
        assert change == "target"
        x.authority._targets = ConnectorTargetCatalog(())


async def test_dependent_validation_has_two_complete_sources_and_two_complete_output_graphs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await validation_fixture(monkeypatch)
    full, projected, graphs = [], [], []
    original_full, original_projection = x.source.read_execution, x.source.current_step
    original_graph = x.out.reader.checked_read

    async def read(request: Any) -> Any:
        full.append(request)
        return await original_full(request)

    async def project(*args: Any) -> Any:
        projected.append(args[0])
        return await original_projection(*args)

    async def graph(*args: Any, **kwargs: Any) -> Any:
        result = await original_graph(*args, **kwargs)
        graphs.append(result)
        return result

    monkeypatch.setattr(x.source, "read_execution", read)
    monkeypatch.setattr(x.source, "current_step", project)
    monkeypatch.setattr(x.out.reader, "checked_read", graph)
    before = deepcopy(x.f.f.rows[DocumentToolDispatchRecord][0].body)
    context = await x.authority.validate(x.dispatch)
    assert context.principal_id == x.dispatch.document.actor_principal_id
    assert len(full) == 2 and len(projected) == 9 and len(graphs) == 2
    assert all(request == x.request.parent for request in [*full, *projected])
    assert all(result.values == {"first": x.out.expected} for result in graphs)
    assert x.f.f.rows[DocumentToolDispatchRecord][0].body == before


@pytest.mark.parametrize(
    "change",
    [
        "native",
        "generation",
        "binding",
        "iam",
        "selected",
        "link",
        "quarantine",
        "registry",
        "environment",
        "target",
        "source_reader",
    ],
)
async def test_revocation_during_output_io_rejects_before_a_document_permission_is_returned(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    x = await validation_fixture(monkeypatch)
    original = x.out.reader._output_metadata
    dispatch_count = len(x.f.f.rows[DocumentToolDispatchRecord])
    changed = False

    async def metadata(*args: Any) -> Any:
        nonlocal changed
        result = await original(*args)
        if not changed:
            changed = True
            revoke(x, change)
        return result

    monkeypatch.setattr(x.out.reader, "_output_metadata", metadata)
    with pytest.raises(
        (AuthorizationDenied, InvalidMutation, IdempotencyConflict, ModelExecutionProofRejected)
    ):
        await x.authority.validate(x.dispatch)
    assert changed and len(x.f.f.rows[DocumentToolDispatchRecord]) == dispatch_count


async def test_projection_is_exact_requires_finish_and_expires_on_every_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await validation_fixture(monkeypatch)
    authorizations = []

    async def authorize(request: Any) -> None:
        authorizations.append(request)
        async with x.f.f as session:
            await x.f.f.writer._authorize(session, request)

    async with x.source.bracketed_read(x.request.parent, authorize) as scope:
        for change in [
            {"dependencies": ()},
            {"decision": x.request.parent.decision.model_copy(update={"task_id": uuid4()})},
            {"step": x.request.parent.step.model_copy(update={"step_key": "first"})},
            {
                "dependencies": (
                    x.request.parent.dependencies[0].model_copy(update={"evidence_id": uuid4()}),
                )
            },
        ]:
            with pytest.raises((InvalidMutation, ValueError)):
                await scope.read(x.request.parent.model_copy(update=change))
        await scope.read(x.request.parent)
        await scope.finish()
        with pytest.raises(InvalidMutation):
            await scope.read(x.request.parent)
    assert len(authorizations) == 4  # Opening, projection before/after, closing.
    with pytest.raises(InvalidMutation):
        await scope.finish()
    with pytest.raises(InvalidMutation):
        async with x.source.bracketed_read(x.request.parent, authorize) as unfinished:
            await unfinished.read(x.request.parent)
    with pytest.raises(InvalidMutation):
        await unfinished.read(x.request.parent)
    with pytest.raises(asyncio.CancelledError):
        async with x.source.bracketed_read(x.request.parent, authorize) as cancelled:
            raise asyncio.CancelledError
    with pytest.raises(InvalidMutation):
        await cancelled.read(x.request.parent)


@pytest.mark.parametrize(
    "change",
    ["iam", "selected", "link", "quarantine", "registry", "environment", "target", "source_reader"],
)
async def test_revocation_during_final_full_source_proof_is_not_hidden_by_projection(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    x = await validation_fixture(monkeypatch)
    original = x.source.read_execution
    calls = 0

    async def full(request: Any) -> Any:
        nonlocal calls
        calls += 1
        result = await original(request)
        if calls == 2:
            revoke(x, change)
        return result

    monkeypatch.setattr(x.source, "read_execution", full)
    with pytest.raises((AuthorizationDenied, InvalidMutation, IdempotencyConflict)):
        await x.authority.validate(x.dispatch)
    assert calls == 2


async def test_final_metadata_refresh_can_project_until_finish_returns_and_never_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await validation_fixture(monkeypatch)

    async def authorize(request: Any) -> None:
        async with x.f.f as session:
            await x.f.f.writer._authorize(session, request)

    async with x.source.bracketed_read(x.request.parent, authorize) as scope:

        async def refresh() -> None:
            assert (
                await scope.read(x.request.parent)
                == (await x.source.read_execution(x.request.parent))[0]
            )

        await scope.finish(refresh)
        with pytest.raises(InvalidMutation):
            await scope.read(x.request.parent)


async def test_iam_revoked_during_native_projection_is_checked_again_before_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await validation_fixture(monkeypatch)
    original = x.source.current_step

    async def current(*args: Any) -> Any:
        result = await original(*args)
        revoke(x, "iam")
        return result

    async def authorize(request: Any) -> None:
        async with x.f.f as session:
            await x.f.f.writer._authorize(session, request)

    monkeypatch.setattr(x.source, "current_step", current)
    with pytest.raises(AuthorizationDenied):
        async with x.source.bracketed_read(x.request.parent, authorize) as scope:
            await scope.read(x.request.parent)
    with pytest.raises(InvalidMutation):
        await scope.read(x.request.parent)


@pytest.mark.parametrize("change", ["native", "generation", "binding", "native_attempt"])
async def test_native_changes_during_final_graph_metadata_refresh_still_reject(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    x = await validation_fixture(monkeypatch)
    original = x.out.reader._recheck_state
    calls = 0

    async def recheck(*args: Any) -> None:
        nonlocal calls
        await original(*args)
        calls += 1
        if calls == 4:
            revoke(x, change)

    monkeypatch.setattr(x.out.reader, "_recheck_state", recheck)
    with pytest.raises((InvalidMutation, ModelExecutionProofRejected, IdempotencyConflict)):
        await x.authority.validate(x.dispatch)
    assert calls == 4


@pytest.mark.parametrize("change", ["output_source", "output_reader"])
async def test_final_metadata_io_cannot_swap_an_independent_output_source_binding(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    x = await validation_fixture(monkeypatch)
    x.out.reader._registrations = SqlCapabilityRegistrations(
        x.f.f.writer._sessions, x.source, x.f.f.writer._authorization
    )
    original = x.out.reader._recheck_state
    calls = 0

    async def recheck(*args: Any) -> None:
        nonlocal calls
        await original(*args)
        calls += 1
        if calls == 4:
            if change == "output_source":
                x.out.reader._registrations._source = object()
            else:
                x.f.checks._outputs = object()

    monkeypatch.setattr(x.out.reader, "_recheck_state", recheck)
    with pytest.raises(InvalidMutation):
        await x.authority.validate(x.dispatch)
    assert calls == 4


@pytest.mark.parametrize("revoke_link", [False, True])
async def test_foreign_dependency_source_keeps_complete_unprojected_graph_reads(
    monkeypatch: pytest.MonkeyPatch,
    revoke_link: bool,
) -> None:
    x = await validation_fixture(monkeypatch)
    foreign = SqlTaskAgentStepReader(
        x.source._sessions, x.source._decisions, x.source._native, x.source._previews
    )
    x.out.reader._registrations = SqlCapabilityRegistrations(
        x.f.f.writer._sessions, foreign, x.f.f.writer._authorization
    )
    primary_full, foreign_full, graphs = 0, 0, 0
    primary_read, foreign_read = x.source.read_execution, foreign.read_execution
    original_graph = x.out.reader._checked_read

    async def primary(request: Any) -> Any:
        nonlocal primary_full
        primary_full += 1
        return await primary_read(request)

    async def other(request: Any) -> Any:
        nonlocal foreign_full
        foreign_full += 1
        result = await foreign_read(request)
        if revoke_link and foreign_full == 2:
            next(
                r for r in x.f.f.rows[ArtifactEvidenceLink] if r.id == x.out.result.link_id
            ).status = "revoked"
        return result

    async def graph(*args: Any, **kwargs: Any) -> Any:
        nonlocal graphs
        graphs += 1
        return await original_graph(*args, **kwargs)

    def no_projection(*args: Any) -> Any:
        raise AssertionError("Foreign dependency sources must not enter a bracket")

    monkeypatch.setattr(x.source, "read_execution", primary)
    monkeypatch.setattr(foreign, "read_execution", other)
    monkeypatch.setattr(x.source, "bracketed_read", no_projection)
    monkeypatch.setattr(x.out.reader, "_checked_read", graph)
    if revoke_link:
        with pytest.raises(InvalidMutation):
            await x.authority.validate(x.dispatch)
        assert foreign_full == 2
    else:
        context = await x.authority.validate(x.dispatch)
        assert context.principal_id == x.dispatch.document.actor_principal_id
        assert (primary_full, foreign_full, graphs) == (5, 4, 2)


@pytest.mark.parametrize("phase", ["initial_source", "pending", "check"])
@pytest.mark.parametrize("change", ["output_source", "output_reader"])
async def test_dependency_source_is_pinned_before_the_first_awaited_source_read(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
    change: str,
) -> None:
    x = await validation_fixture(monkeypatch)
    x.out.reader._registrations = SqlCapabilityRegistrations(
        x.f.f.writer._sessions, x.source, x.f.f.writer._authorization
    )
    name = (
        "read_execution"
        if phase == "initial_source"
        else "_pending_native"
        if phase == "pending"
        else "_check"
    )
    owner = x.source if phase == "initial_source" else x.authority
    original = getattr(owner, name)
    changed = False

    async def read(*args: Any, **kwargs: Any) -> Any:
        nonlocal changed
        result = await original(*args, **kwargs)
        if not changed:
            changed = True
            if change == "output_source":
                x.out.reader._registrations._source = object()
            else:
                x.f.checks._outputs = object()
        return result

    monkeypatch.setattr(owner, name, read)
    with pytest.raises(InvalidMutation):
        await x.authority.validate(x.dispatch)
    assert changed
