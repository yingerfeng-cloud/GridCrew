"""Nested validation shares immutable semantics within one fully fenced read only."""

from typing import Any

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_contracts.model_execution import ModelExecutionProofRejected

from tests.fixtures.m3_document_validation import validation_fixture
from tests.test_m3_document_source_projection import revoke


async def test_nested_read_matches_full_path_with_two_complete_source_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await validation_fixture(monkeypatch)
    checks = x.f.checks
    expected = (await checks._nested_call(x.request, _source=None, _states=None))[:2]
    full, projected, graphs = [], [], []
    original_full, original_current = x.source.read_execution, x.source.current_step
    original_outputs = x.out.reader.checked_read

    async def complete(request: Any) -> Any:
        full.append(request)
        return await original_full(request)

    async def current(*args: Any) -> Any:
        projected.append(args[0])
        return await original_current(*args)

    async def outputs(*args: Any, **kwargs: Any) -> Any:
        result = await original_outputs(*args, **kwargs)
        graphs.append(result)
        return result

    monkeypatch.setattr(x.source, "read_execution", complete)
    monkeypatch.setattr(x.source, "current_step", current)
    monkeypatch.setattr(x.out.reader, "checked_read", outputs)
    assert await checks._check_nested(x.request) == expected
    assert len(full) == 2 and len(projected) == 6 and len(graphs) == 2
    assert all(request == x.request.parent for request in [*full, *projected])
    assert all(result.values == {"first": x.out.expected} for result in graphs)


@pytest.mark.parametrize("phase", ["output", "final_source"])
@pytest.mark.parametrize(
    "change",
    [
        "native",
        "generation",
        "binding",
        "native_attempt",
        "iam",
        "selected",
        "link",
        "quarantine",
        "registry",
        "environment",
        "source_reader",
    ],
)
async def test_nested_read_rejects_revocation_across_both_io_boundaries(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
    change: str,
) -> None:
    x = await validation_fixture(monkeypatch)
    target = x.out.reader if phase == "output" else x.source
    method = "_output_metadata" if phase == "output" else "read_execution"
    original = getattr(target, method)
    calls = 0

    async def changed(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        result = await original(*args, **kwargs)
        calls += 1
        if calls == (1 if phase == "output" else 2):
            revoke(x, change)
        return result

    monkeypatch.setattr(target, method, changed)
    with pytest.raises(
        (AuthorizationDenied, InvalidMutation, IdempotencyConflict, ModelExecutionProofRejected)
    ):
        await x.f.checks._check_nested(x.request)
    assert calls >= (1 if phase == "output" else 2)


@pytest.mark.parametrize("change", ["native", "generation", "binding", "native_attempt"])
async def test_native_is_still_current_after_final_graph_metadata_reads(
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
    with pytest.raises((InvalidMutation, IdempotencyConflict, ModelExecutionProofRejected)):
        await x.f.checks._check_nested(x.request)
    assert calls == 4
