"""Review publication/reuse keep real HTTP results and explicit SQL/native/IAM test ports."""

from contextlib import asynccontextmanager
from typing import Any

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.delivery_review import review_delivery
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_persistence.capability_result_models import SkillRunResult

from tests.fixtures.m3_delivery_review import review_fixture
from tests.integration.m3_document_service import Service
from tests.integration.m3_document_service import service as service
from tests.test_m3_result_read_projection import revoke

pytestmark = pytest.mark.integration


async def test_review_reuse_matches_complete_read_with_two_full_source_reads(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, executor = await review_fixture(monkeypatch, service)
    result = await executor.execute(request)
    store = executor._results
    original_scope = f.outputs._validation_scope

    @asynccontextmanager
    async def complete(*args: Any) -> Any:
        yield None

    monkeypatch.setattr(f.outputs, "_validation_scope", complete)
    expected = await store.reuse(request)
    monkeypatch.setattr(f.outputs, "_validation_scope", original_scope)
    reader = f.f.f.writer._source
    original = reader.read_execution
    entries = []

    async def full(step: Any) -> Any:
        entries.append(step)
        return await original(step)

    monkeypatch.setattr(reader, "read_execution", full)
    before = {model: len(rows) for model, rows in f.f.f.rows.items()}
    assert await store.reuse(request) == expected == result
    assert entries == [request, request]
    assert {model: len(rows) for model, rows in f.f.f.rows.items()} == before
    assert len(service.journal) == 2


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
async def test_review_reuse_rejects_changes_during_io_and_after_final_source(
    monkeypatch: pytest.MonkeyPatch, service: Service, phase: str, change: str
) -> None:
    f, request, executor = await review_fixture(monkeypatch, service)
    await executor.execute(request)
    reader = f.f.f.writer._source
    target = f.outputs if phase == "output" else reader
    method = "_output_metadata" if phase == "output" else "read_execution"
    original = getattr(target, method)
    calls = 0

    async def changed(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        value = await original(*args, **kwargs)
        calls += 1
        if calls == (1 if phase == "output" else 2):
            revoke(f, executor._results, "skill", change)
        return value

    monkeypatch.setattr(target, method, changed)
    with pytest.raises(
        (AuthorizationDenied, IdempotencyConflict, InvalidMutation, ModelExecutionProofRejected)
    ):
        await executor._results.reuse(request)
    assert calls >= (1 if phase == "output" else 2)
    assert len(service.journal) == 2 and len(f.f.f.rows[SkillRunResult]) == 1


async def test_review_callbacks_match_complete_path_and_expire_before_publication(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, executor = await review_fixture(monkeypatch, service)
    store = executor._results
    original = f.f.f.writer._source.read_execution
    original_scope = f.outputs._validation_scope
    output_read = f.outputs._checked_read
    active, baseline, entries, complete_entries, retained, origins = False, False, [], [], [], []

    async def full(step: Any) -> Any:
        if active:
            entries.append(step)
        elif baseline:
            complete_entries.append(step)
        return await original(step)

    async def graph(*args: Any, **kwargs: Any) -> Any:
        if active:
            retained.append(kwargs["_source"])
        return await output_read(*args, **kwargs)

    @asynccontextmanager
    async def complete(*args: Any) -> Any:
        yield None

    async def publication(exact: Any, verify: Any) -> Any:
        nonlocal active, baseline
        assert exact == request
        monkeypatch.setattr(f.outputs, "_validation_scope", complete)
        baseline = True
        async with store._sessions() as session:
            expected = await verify(session)
        baseline = False
        monkeypatch.setattr(f.outputs, "_validation_scope", original_scope)
        for _ in range(2):
            active = True
            async with store._sessions() as session:
                origins.append(await verify(session))
            active = False
            assert origins[-1] == expected
            with pytest.raises(InvalidMutation, match="read boundary"):
                await retained[-1](request)
        # Explicit publication test port: exercise the real callbacks, but do
        # not synthesize or claim a published review result.
        return request.dependencies[0]

    monkeypatch.setattr(f.f.f.writer._source, "read_execution", full)
    monkeypatch.setattr(f.outputs, "_checked_read", graph)
    monkeypatch.setattr(store, "_publish", publication)
    await store.execute(request)
    assert entries == [request] * 4 and origins[0] == origins[1]
    assert len(retained) == 4  # Each callback reads both documents before and after computation.
    assert len(complete_entries) > 2
    assert not f.f.f.rows.get(SkillRunResult) and len(service.journal) == 2


@pytest.mark.parametrize("change", ["iam", "selected", "native", "generation", "registry"])
async def test_review_rejects_revocation_while_computing_before_any_result_write(
    monkeypatch: pytest.MonkeyPatch, service: Service, change: str
) -> None:
    f, request, executor = await review_fixture(monkeypatch, service)
    from gridcrew_persistence import delivery_review_skill_results as module

    calls = 0

    async def changed(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        output = await review_delivery(*args, **kwargs)
        calls += 1
        revoke(f, executor._results, "skill", change)
        return output

    monkeypatch.setattr(module, "review_delivery", changed)
    with pytest.raises(
        (AuthorizationDenied, IdempotencyConflict, InvalidMutation, ModelExecutionProofRejected)
    ):
        await executor.execute(request)
    assert calls == 1
    assert not f.f.f.rows.get(SkillRunResult) and len(service.journal) == 2
