"""Actual journal/raw-observation/gateway paths; SQL/native/HTTP are explicit software ports."""

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_persistence.model_call_models import ModelCall
from gridcrew_persistence.model_task_usage import SqlModelTaskUsageLimits
from gridcrew_persistence.model_task_usage_ports import ModelTaskUsageProof

from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture
from tests.fixtures.m3_model_failover import FailoverFixture


def select_usage(
    f: CognitiveInvocationFixture, monkeypatch: pytest.MonkeyPatch, *, cap: int = 60000
) -> list[bool]:
    execute, scalar = f.execute, f.scalar
    observed_call_locks: list[bool] = []

    async def rows(query: Any, parameters: Any = None) -> Any:
        descriptions: Any = getattr(query, "column_descriptions", ())
        if len(descriptions) == 3 and descriptions[0]["entity"] is ModelCall:
            attempts = (getattr(f, "attempts", {}) or {1: f.attempt}).values()
            return SimpleNamespace(all=lambda: [(f.call, a, f.operation) for a in attempts])
        return await execute(query, parameters)

    async def one(query: Any) -> Any:
        if query.column_descriptions[0].get("entity") is ModelCall:
            observed_call_locks.append(query._for_update_arg is not None)
        return await scalar(query)

    monkeypatch.setattr(f, "execute", rows)
    monkeypatch.setattr(f, "scalar", one)
    f.grant = replace(
        f.grant,
        model_policy_reference=f.prepared.request.policy,
        model_policy_definition=ModelPolicyDefinition(name="software", max_case_tokens=cap),
    )
    guard = SqlModelTaskUsageLimits(f.proof, enabled=True)
    f.journal._usage_limits = guard
    f.store._usage_limits = guard
    return observed_call_locks


@pytest.mark.parametrize("cap,state", [(60000, "candidate"), (1, "failed")])
async def test_real_stored_usage_is_checked_before_a_cognitive_decision_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
    cap: int,
    state: str,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    locks = select_usage(f, monkeypatch, cap=cap)
    try:
        result = await BoundedCognitiveRuntime(f.gateway, f.producer).run(f.prepared.request)
        assert result.invocation.state == state
        assert (result.decision is not None) == (state == "candidate")
        assert f.posts == 1 and len(f.receipts) == 1
        assert False in locks and True in locks
        assert f.reservation.state == "pending"
        assert (await f.gateway.invoke(f.prepared.request)).state == state and f.posts == 1
    finally:
        await f.http.aclose()


async def test_missing_actual_usage_stops_without_a_candidate_or_automatic_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    select_usage(f, monkeypatch)
    body = json.loads(f.body)
    body.pop("usage", None)
    f.body = json.dumps(body).encode()
    try:
        result = await BoundedCognitiveRuntime(f.gateway, f.producer).run(f.prepared.request)
        assert result.invocation.state == "unknown" and result.decision is None
        assert result.invocation.reason_code == "model.task_usage_unavailable"
        assert f.posts == 1 and len(f.receipts) == 1 and f.reservation.state == "pending"
    finally:
        await f.http.aclose()


async def test_raw_proven_primary_nonacceptance_can_still_use_one_real_software_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FailoverFixture(monkeypatch)
    select_usage(f, monkeypatch)
    try:
        result = await BoundedCognitiveRuntime(f.gateway, f.producer).run(f.prepared.request)
        assert result.invocation.state == "candidate" and result.decision is not None
        assert f.sent_targets == [t.model for t in f.targets]
        assert f.posts == 2 and len(f.receipts) == 2 and f.reservation.state == "pending"
        assert (await f.gateway.invoke(f.prepared.request)).state == "candidate" and f.posts == 2
    finally:
        await f.http.aclose()


async def test_selected_but_disabled_guard_refuses_before_any_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    guard = SqlModelTaskUsageLimits(f.proof)
    f.journal._usage_limits = guard
    try:
        with pytest.raises(InvalidMutation, match="disabled"):
            await f.gateway.invoke(f.prepared.request)
        assert f.posts == 0 and f.attempt.sent_at is None and f.reservation.sent_at is None
    finally:
        await f.http.aclose()


async def test_current_send_permission_is_rechecked_after_task_usage_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)

    async def revoke(*_: object) -> None:
        f.deny_authority = True

    f.journal._usage_limits = cast(
        ModelTaskUsageProof,
        SimpleNamespace(
            verify_sending=revoke, lock_receipt=AsyncMock(), verify_candidate=AsyncMock()
        ),
    )
    try:
        with pytest.raises(AuthorizationDenied):
            await f.gateway.invoke(f.prepared.request)
        assert f.posts == 0 and f.attempt.sent_at is None and not f.receipts
    finally:
        await f.http.aclose()
