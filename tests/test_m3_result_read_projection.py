"""Real result readers retain graph/IAM/native fences within one read-only scope."""

from contextlib import asynccontextmanager
from copy import copy
from dataclasses import replace
from typing import Any

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.models import ArtifactEvidenceLink

from tests.integration.m3_document_service import Service
from tests.integration.m3_document_service import service as service
from tests.test_m3_citation_skill_execution import setup

pytestmark = pytest.mark.integration


def revoke(f: Any, publisher: Any, kind: str, change: str) -> None:
    if change == "iam":
        f.f.f.f.original_grants = (f.f.f.f.original_policy,)
    elif change == "selected":
        f.f.permission.effect = "deny"
    elif change == "native":
        f.f.f.deny_native = True
    elif change == "generation":
        f.f.f.f.chain.current_generation += 1
    elif change == "registry":
        f.f.f.f.d.status = "disabled"
    elif change == "environment":
        value = f.f.environments.get_version.return_value
        f.f.environments.get_version.return_value = replace(
            value, object=replace(value.object, status="disabled")
        )
    elif change == "link":
        model = SkillRunResult if kind == "skill" else ToolCallResult
        link = f.f.f.rows[model][0].link_id
        next(r for r in f.f.f.rows[ArtifactEvidenceLink] if r.id == link).status = "revoked"
    elif change == "source_reader":
        f.f.f.writer._source = object()
    else:
        assert change == "output_reader"
        publisher._outputs = copy(f.outputs)


@pytest.mark.parametrize("kind", ["skill", "document"])
async def test_reuse_matches_complete_path_with_two_full_source_reads(
    monkeypatch: pytest.MonkeyPatch,
    service: Service,
    kind: str,
) -> None:
    f, request, skills, tools, _, executor = await setup(monkeypatch, service)
    await executor.execute(request)
    original_scope = f.outputs._validation_scope

    @asynccontextmanager
    async def complete(*args: Any) -> Any:
        yield None

    monkeypatch.setattr(f.outputs, "_validation_scope", complete)
    expected = await skills.reuse(request) if kind == "skill" else await tools.reuse(f.request)
    monkeypatch.setattr(f.outputs, "_validation_scope", original_scope)
    reader = f.f.f.writer._source
    original = reader.read_execution
    entries = []

    async def full(step: Any) -> Any:
        entries.append(step)
        return await original(step)

    monkeypatch.setattr(reader, "read_execution", full)
    before = {model: len(rows) for model, rows in f.f.f.rows.items()}
    assert (
        await skills.reuse(request) if kind == "skill" else await tools.reuse(f.request)
    ) == expected
    assert entries == [request, request]
    assert {model: len(rows) for model, rows in f.f.f.rows.items()} == before
    assert len(service.journal) == 1


@pytest.mark.parametrize("kind", ["skill", "document"])
@pytest.mark.parametrize("phase", ["output", "final_source"])
@pytest.mark.parametrize(
    "change",
    [
        "iam",
        "selected",
        "native",
        "generation",
        "registry",
        "environment",
        "link",
        "source_reader",
        "output_reader",
    ],
)
async def test_reuse_rejects_changes_during_io_and_after_final_source(
    monkeypatch: pytest.MonkeyPatch,
    service: Service,
    kind: str,
    phase: str,
    change: str,
) -> None:
    f, request, skills, tools, _, executor = await setup(monkeypatch, service)
    await executor.execute(request)
    publisher = skills if kind == "skill" else tools
    reader = f.f.f.writer._source
    target = f.outputs if phase == "output" else reader
    method = "_output_metadata" if phase == "output" else "read_execution"
    original = getattr(target, method)
    calls = 0

    async def changed(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        result = await original(*args, **kwargs)
        calls += 1
        if calls == (1 if phase == "output" else 2):
            revoke(f, publisher, kind, change)
        return result

    monkeypatch.setattr(target, method, changed)
    with pytest.raises(
        (AuthorizationDenied, InvalidMutation, IdempotencyConflict, ModelExecutionProofRejected)
    ):
        (await skills.reuse(request) if kind == "skill" else await tools.reuse(f.request))
    assert calls >= (1 if phase == "output" else 2)
    assert len(service.journal) == 1


async def test_publication_callbacks_each_finish_and_expire_before_any_write(
    monkeypatch: pytest.MonkeyPatch,
    service: Service,
) -> None:
    f, request, skills, tools, gateway, _ = await setup(monkeypatch, service)
    child = await gateway.execute_and_publish(await skills.prepare(request), tools)
    original = f.f.f.writer._source.read_execution
    output_read = f.outputs._checked_read
    active, entries, retained, origins = False, [], [], []

    async def full(step: Any) -> Any:
        if active:
            entries.append(step)
        return await original(step)

    async def graph(*args: Any, **kwargs: Any) -> Any:
        if active:
            retained.append(kwargs["_source"])
        return await output_read(*args, **kwargs)

    async def publication(exact: Any, verify: Any) -> Any:
        nonlocal active
        assert exact == request
        for _ in range(2):
            active = True
            async with skills._sessions() as session:
                origins.append(await verify(session))
            active = False
            with pytest.raises(InvalidMutation, match="read boundary"):
                await retained[-1](request)
        return child

    monkeypatch.setattr(f.f.f.writer._source, "read_execution", full)
    monkeypatch.setattr(f.outputs, "_checked_read", graph)
    # Explicit publication boundary: both real verification callbacks run, no
    # publication writes are simulated as a successful real Skill result.
    monkeypatch.setattr(skills, "_publish", publication)
    await skills.capture(request, child)
    assert entries == [request] * 4 and origins[0] == origins[1]
    assert not f.f.f.rows.get(SkillRunResult) and len(service.journal) == 1
