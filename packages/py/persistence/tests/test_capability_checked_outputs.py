"""Complete dependency graph reads share only their already-checked immutable source."""

from copy import copy
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, policy_checksum
from gridcrew_persistence.capability_outputs import CheckedCapabilityOutputs

from tests.fixtures.m3_capability_calls import call_fixture
from tests.fixtures.m3_capability_outputs import output_fixture


async def test_two_independent_checked_graphs_keep_four_actual_source_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await output_fixture(monkeypatch)
    checks, request = f.f.checks, f.f.f.request
    source = checks._registrations._source
    reads = AsyncMock(wraps=source.read)
    graphs = AsyncMock(wraps=f.reader.checked_read)
    current = AsyncMock(wraps=checks._current)
    monkeypatch.setattr(source, "read", reads)
    monkeypatch.setattr(f.reader, "checked_read", graphs)
    monkeypatch.setattr(checks, "_current", current)
    checked = await checks.check(request)
    assert checked.parameters == f.parameters
    assert reads.await_count == 4 and graphs.await_count == 2 and current.await_count == 2
    result = await f.reader.checked_read(request)
    assert isinstance(result, CheckedCapabilityOutputs) and result.values == {"first": f.expected}
    assert result.source.request == request
    assert await f.reader.read(request) == result.values


async def test_different_source_instances_retain_the_original_six_read_authorities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await output_fixture(monkeypatch)
    checks, request = f.f.checks, f.f.f.request
    own_source = checks._registrations._source
    other_registrations = copy(f.reader._registrations)
    other_source = copy(own_source)
    other_registrations._source = other_source
    f.reader._registrations = other_registrations
    own_reads, other_reads = AsyncMock(wraps=own_source.read), AsyncMock(wraps=other_source.read)
    graphs = AsyncMock(wraps=f.reader.checked_read)
    monkeypatch.setattr(own_source, "read", own_reads)
    monkeypatch.setattr(other_source, "read", other_reads)
    monkeypatch.setattr(f.reader, "checked_read", graphs)
    await checks.check(request)
    assert own_reads.await_count == 2 and other_reads.await_count == 4
    graphs.assert_not_awaited()


async def test_no_dependencies_keep_both_original_source_and_current_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await call_fixture(monkeypatch)
    source = f.checks._registrations._source
    reads, current = AsyncMock(wraps=source.read), AsyncMock(wraps=f.checks._current)
    monkeypatch.setattr(source, "read", reads)
    monkeypatch.setattr(f.checks, "_current", current)
    await f.checks.check(f.f.request)
    assert reads.await_count == 2 and current.await_count == 2


@pytest.mark.parametrize("graph", [1, 2])
@pytest.mark.parametrize("change", ["source", "native", "iam"])
async def test_each_graph_rejects_changes_before_a_checked_result_can_escape(
    monkeypatch: pytest.MonkeyPatch, graph: int, change: str
) -> None:
    f = await output_fixture(monkeypatch)
    checks, request = f.f.checks, f.f.f.request
    source = checks._registrations._source
    original_read, original_verify = source.read, source._native.verify
    original_download = f.download_bounded
    entries = 0

    async def read(*args: Any, **kwargs: Any) -> Any:
        nonlocal entries
        entries += 1
        value = await original_read(*args, **kwargs)
        if change == "source" and entries == 2 * graph:
            changed = value.request.step.model_copy(update={"tool_operations": 0})
            return replace(value, request=value.request.model_copy(update={"step": changed}))
        return value

    async def verify(*args: Any, **kwargs: Any) -> Any:
        await original_verify(*args, **kwargs)
        if change == "native" and entries == 2 * graph:
            raise InvalidMutation("Actual native checkpoint changed during graph read")
        return None

    async def download(*args: Any, **kwargs: Any) -> Any:
        value = await original_download(*args, **kwargs)
        if change == "iam" and entries == 2 * graph - 1:
            actor = f.f.f.f
            actor.original_grants = tuple(
                replace(
                    grant,
                    actions=tuple(a for a in grant.actions if a != "artifact:download"),
                    checksum=policy_checksum(
                        effect=grant.effect,
                        actions=tuple(a for a in grant.actions if a != "artifact:download"),
                        conditions=dict(grant.conditions),
                    ),
                )
                for grant in actor.original_grants
            )
        return value

    monkeypatch.setattr(source, "read", read)
    monkeypatch.setattr(source._native, "verify", verify)
    monkeypatch.setattr(f.f.f.f.d.artifacts.download_bounded, "side_effect", download)
    current = AsyncMock(wraps=checks._current)
    monkeypatch.setattr(checks, "_current", current)
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await checks.check(request)
    assert current.await_count == graph - 1


@pytest.mark.parametrize("change", ["source", "output"])
async def test_independent_graph_results_must_still_match_between_reads(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await output_fixture(monkeypatch)
    original = f.reader.checked_read
    graphs = 0

    async def read(*args: Any, **kwargs: Any) -> CheckedCapabilityOutputs:
        nonlocal graphs
        result = await original(*args, **kwargs)
        graphs += 1
        if graphs == 2:
            if change == "source":
                step = result.source.request.step.model_copy(update={"tool_operations": 0})
                source = replace(
                    result.source,
                    request=result.source.request.model_copy(update={"step": step}),
                )
                return replace(result, source=source)
            return replace(
                result, values={"first": f.expected.model_copy(update={"line_count": 999})}
            )
        return result

    monkeypatch.setattr(f.reader, "checked_read", read)
    message = "Capability source changed" if change == "source" else "predecessor output changed"
    with pytest.raises(InvalidMutation, match=message):
        await f.f.checks.check(f.f.f.request)
    assert graphs == 2
