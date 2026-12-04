"""Output-read action batching over actual IAM/SQL and the actual persisted graph reader."""

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_application import AuthorizationDenied
from gridcrew_application.authorization_capture import capture_authorizations
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_persistence import capability_outputs as module
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.models import RolePolicyBinding
from gridcrew_persistence.selected_permissions import require_current_actions
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tests.fixtures.m3_capability_outputs import output_fixture
from tests.test_m3_selected_permission_sets import case as case
from tests.test_m3_selected_permission_sets import snapshots


def actions_reader(case: SimpleNamespace) -> SqlTaskCapabilityOutputs:
    reader = object.__new__(SqlTaskCapabilityOutputs)
    reader._registrations = cast(
        SqlCapabilityRegistrations, SimpleNamespace(_authorization=case.authorization)
    )
    return reader


async def actions(case: SimpleNamespace, state: Any, requests: tuple[Any, ...]) -> None:
    await actions_reader(case)._actions(cast(AsyncSession, case.port), state, requests)


async def test_empty_requests_are_an_exact_noop_even_without_policy_groups(
    case: SimpleNamespace,
) -> None:
    before = [case.targets[0]]
    state = SimpleNamespace(groups=(), subject=case.subject, targets=list(before))
    await actions(case, state, ())
    assert state.targets == before and not case.port.queries and snapshots(case) == 0


async def test_all_requests_share_two_real_iam_snapshots_and_preserve_targets_and_origins(
    case: SimpleNamespace,
) -> None:
    requests = case.targets * 3
    state = SimpleNamespace(
        groups=((case.first,), (case.second, case.first)),
        subject=case.subject,
        targets=[case.targets[0]],
    )
    with capture_authorizations() as capture:
        await actions(case, state, requests)
    assert snapshots(case) == 2 and len(case.iam_queries) == 2
    assert len(case.port.queries) == 2
    assert state.targets == [case.targets[0], *requests]
    assert len([c for c in capture.checks if c.origin == "selected_policy"]) == 2 * len(requests)
    for target, _ in case.targets:
        checks = [
            c
            for c in capture.checks
            if c.action == target.action and c.resource_id == target.resource_id
        ]
        assert len([c for c in checks if c.origin == "iam"]) == 6
        assert len([c for c in checks if c.origin == "selected_policy"]) == 6
    assert len({c.snapshot_checksum for c in capture.checks if c.origin == "final_action"}) == 1


@pytest.mark.parametrize("group", [0, 1])
@pytest.mark.parametrize("effect", ["allow", "deny"])
async def test_each_policy_group_must_allow_every_request_before_targets_are_added(
    case: SimpleNamespace, group: int, effect: str
) -> None:
    groups = list(case.groups)
    groups[group] = (case.policy(effect=effect, actions=("workspace:read",)),)
    state = SimpleNamespace(groups=tuple(groups), subject=case.subject, targets=[])
    with pytest.raises(AuthorizationDenied):
        await actions(case, state, case.targets)
    assert not state.targets


@pytest.mark.parametrize("when", ["before", "during"])
async def test_real_iam_missing_or_revoked_binding_prevents_target_accumulation(
    case: SimpleNamespace, when: str
) -> None:
    def revoke() -> None:
        with Session(case.engine) as session:
            session.execute(delete(RolePolicyBinding))
            session.commit()

    if when == "before":
        revoke()
    else:
        case.port.after_read = revoke
    state = SimpleNamespace(groups=case.groups, subject=case.subject, targets=[])
    with pytest.raises(AuthorizationDenied):
        await actions(case, state, case.targets)
    assert not state.targets and snapshots(case) == (1 if when == "before" else 2)


async def test_cancelled_policy_io_never_accumulates_targets(case: SimpleNamespace) -> None:
    def cancel() -> None:
        raise asyncio.CancelledError

    case.port.after_read = cancel
    state = SimpleNamespace(groups=case.groups, subject=case.subject, targets=[])
    with pytest.raises(asyncio.CancelledError):
        await actions(case, state, case.targets)
    assert not state.targets


@pytest.mark.parametrize("document", [False, True])
async def test_actual_output_reader_rereads_source_and_keeps_whole_graph_final_actions(
    monkeypatch: pytest.MonkeyPatch, document: bool
) -> None:
    out = await output_fixture(monkeypatch, document=document)
    source = out.f.f.writer._source
    original_source, original_final = source.read, require_current_actions
    source_calls: list[object] = []
    finals: list[tuple[Any, ...]] = []

    async def read(request: Any) -> Any:
        source_calls.append(request)
        return await original_source(request)

    async def final(authorization: Any, subject: Any, targets: tuple[Any, ...]) -> Any:
        finals.append(targets)
        return await original_final(authorization, subject, targets)

    monkeypatch.setattr(source, "read", read)
    monkeypatch.setattr(module, "require_current_actions", final)
    native_before = out.f.f.native_calls
    for _ in range(2):
        result = await out.reader.read(out.f.f.request)
        assert result == {"first": out.expected}
    assert len(source_calls) >= 4 and out.f.f.native_calls > native_before
    assert len(finals) == 2
    required = {
        "execution:read",
        "skill:read",
        "tool:read",
        "evidence:read",
        "artifact:read",
        "artifact:download",
        "policy:read",
        "data_scope_policy:read",
    }
    assert all(required <= {target.action for target, _ in targets} for targets in finals)
    assert all(len(targets) == len(set(targets)) for targets in finals)


async def test_actual_source_reader_observes_native_revocation_during_graph_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = await output_fixture(monkeypatch)
    source = out.f.f.writer._source
    original, calls = source.read, []

    async def read(request: Any) -> Any:
        calls.append(request)
        value = await original(request)
        out.f.f.deny_native = True
        return value

    monkeypatch.setattr(source, "read", read)
    with pytest.raises(ModelExecutionProofRejected):
        await out.reader.read(out.f.f.request)
    assert len(calls) >= 2
