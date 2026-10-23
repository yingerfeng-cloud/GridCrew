"""Actual Temporal-decision writer, real policy evaluator, explicit software I/O ports."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationSnapshot,
    IdempotencyConflict,
    InvalidMutation,
    PolicyGrant,
    policy_checksum,
)
from gridcrew_contracts.approval_authorizations import APPROVAL_AUTHORIZATION_KIND
from gridcrew_persistence.models import (
    Approval,
    ApprovalDecision,
    ApprovalRound,
    Principal,
    Task,
    TaskCommand,
)

from tests.fixtures.m3_approval_authorizations import (
    ApprovalAuthorizationFixture,
    approval_authorization_fixture,
)


def assert_uncommitted(p: ApprovalAuthorizationFixture, events: int) -> None:
    assert not p.f.decisions and not p.f.command_receipts
    assert p.f.rounds[p.message.approval_id, p.message.round].status_view == "pending"
    assert not any(r.source_kind == APPROVAL_AUTHORIZATION_KIND for r in p.f.evidence.values())
    assert len(p.f.usage_events) == events


async def test_original_capture_preserves_distinct_initial_and_final_real_attributes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await approval_authorization_fixture(monkeypatch)
    body = p.envelope
    assert body.stage == "temporal_decision"
    assert len(body.initial.checks) == 1 and len(body.final.checks) == 2
    first = body.initial.checks[0]
    assert first.action == "approval:decide" and first.owner_principal_id is None
    assert first.resource_status is None
    assert {c.action for c in body.final.checks} == {"approval:decide", "execution:operate"}
    assert all(c.owner_principal_id == p.f.task.owner_principal_id for c in body.final.checks)
    assert p.document.check_count == 3 and p.document.body_bytes < 262144
    assert p.decision.authorization_result["allowed"] is True
    reference = p.decision.authorization_result["original_authorization"]
    assert isinstance(reference, dict)
    assert reference["evidence_id"] == str(p.evidence.id)


async def test_new_agent_decision_requires_configured_writer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await approval_authorization_fixture(monkeypatch, produce=False)
    p.f.approval_store._authorizations = None
    before = dict(p.f.blobs.data)
    result = await p.f.approval_store.decide(
        p.message, workflow_id=p.f.frame.child_workflow_id, run_id="synthetic-child-run"
    )
    assert result.phase == "rejected" and result.result_code == "approval_authorization_unavailable"
    assert not p.f.decisions and p.f.blobs.data == before


@pytest.mark.parametrize("identity", ["human", "executor"])
async def test_collector_cannot_be_original_decision_actor_or_executor(
    monkeypatch: pytest.MonkeyPatch,
    identity: str,
) -> None:
    p = await approval_authorization_fixture(monkeypatch, produce=False)
    writer = p.f.approval_store._authorizations
    assert writer is not None
    writer.collector = replace(
        writer.collector,
        principal_id=p.command.actor_id
        if identity == "human"
        else p.f.frame.execution_principal_id,
    )
    events, before = len(p.f.usage_events), dict(p.f.blobs.data)
    with pytest.raises(AuthorizationDenied):
        await p.produce()
    assert p.f.blobs.data == before
    assert_uncommitted(p, events)


@pytest.mark.parametrize("who", ["human", "collector", "executor"])
@pytest.mark.parametrize("when", ["put", "head", "get"])
async def test_revocation_during_private_archive_never_accepts_decision(
    monkeypatch: pytest.MonkeyPatch,
    who: str,
    when: str,
) -> None:
    p = await approval_authorization_fixture(monkeypatch, produce=False)
    identity = {
        "human": p.command.actor_id,
        "collector": p.f.collector.principal_id,
        "executor": p.f.frame.execution_principal_id,
    }[who]
    events, gets = len(p.f.usage_events), 0
    original_put, original_head, original_get = (
        p.f.blobs.put_bytes,
        p.f.blobs.head,
        p.f.blobs.get_bytes_bounded,
    )

    def put(key: str, content: bytes, **kwargs: Any) -> None:
        original_put(key, content, **kwargs)
        if "/approval-authorizations/" in key and when == "put":
            p.iam.denied_principals.add(identity)

    def head(key: str) -> Any:
        value = original_head(key)
        if "/approval-authorizations/" in key and when == "head":
            p.iam.denied_principals.add(identity)
        return value

    def get(key: str, bound: int) -> bytes:
        nonlocal gets
        value = original_get(key, bound)
        if "/approval-authorizations/" in key:
            gets += 1
            if when == "get":
                p.iam.denied_principals.add(identity)
        return value

    monkeypatch.setattr(p.f.blobs, "put_bytes", put)
    monkeypatch.setattr(p.f.blobs, "head", head)
    monkeypatch.setattr(p.f.blobs, "get_bytes_bounded", get)
    with pytest.raises((AuthorizationDenied, InvalidMutation)):
        await p.produce()
    assert gets == (0 if who == "collector" and when in {"put", "head"} else 1)
    assert_uncommitted(p, events)


async def test_late_fact_io_recheck_rolls_back_evidence_decision_receipts_and_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await approval_authorization_fixture(monkeypatch, produce=False)
    events, original = len(p.f.usage_events), p.f.add

    def add(row: Any) -> None:
        original(row)
        if isinstance(row, ApprovalDecision):
            assert any(r.source_kind == APPROVAL_AUTHORIZATION_KIND for r in p.f.evidence.values())
            p.iam.denied_principals.add(p.command.actor_id)

    monkeypatch.setattr(p.f, "add", add)
    with pytest.raises(AuthorizationDenied):
        await p.produce()
    assert_uncommitted(p, events)
    assert any("/approval-authorizations/" in key for key in p.f.blobs.data)


async def test_human_revocation_during_last_source_reread_reaches_final_iam_fence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await approval_authorization_fixture(monkeypatch, produce=False)
    original, events, changed = p.f.scalar, len(p.f.usage_events), False

    async def scalar(query: Any) -> Any:
        nonlocal changed
        row = await original(query)
        if p.f.decisions and query.column_descriptions[0]["entity"] is TaskCommand:
            changed = True
            p.iam.denied_principals.add(p.command.actor_id)
        return row

    monkeypatch.setattr(p.f, "scalar", scalar)
    with pytest.raises(AuthorizationDenied):
        await p.produce()
    assert changed
    assert_uncommitted(p, events)


@pytest.mark.parametrize("change", ["deadline", "native", "owner", "input"])
async def test_archive_cannot_extend_original_qualification(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    p = await approval_authorization_fixture(monkeypatch, produce=False)
    events, original = len(p.f.usage_events), p.f.blobs.put_bytes

    def put(key: str, content: bytes, **kwargs: Any) -> None:
        original(key, content, **kwargs)
        if "/approval-authorizations/" not in key:
            return
        if change == "deadline":
            p.f.rounds[p.message.approval_id, p.message.round].deadline_at = datetime.now(
                UTC
            ) - timedelta(seconds=1)
        elif change == "native":
            p.f.round_native_denied = True
        elif change == "owner":
            p.f.task.owner_principal_id = uuid4()
        else:
            p.f.task.input_digest = "f" * 64

    monkeypatch.setattr(p.f.blobs, "put_bytes", put)
    with pytest.raises((AuthorizationDenied, InvalidMutation, ValueError)):
        await p.produce()
    assert_uncommitted(p, events)


async def test_terminal_replay_never_recreates_or_requires_original_sidecar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await approval_authorization_fixture(monkeypatch)
    del p.decision.authorization_result["original_authorization"]
    del p.f.evidence[p.evidence.id]
    before = dict(p.f.blobs.data), p.f.blobs.writes, len(p.f.usage_events)
    p.iam.denied_principals.add(p.command.actor_id)
    assert await p.produce() == p.outcome
    assert before == (dict(p.f.blobs.data), p.f.blobs.writes, len(p.f.usage_events))
    assert len(p.f.decisions) == 1 and len(p.f.command_receipts) == 2
    assert "original_authorization" not in p.decision.authorization_result


async def test_existing_evidence_identity_is_never_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    p = await approval_authorization_fixture(monkeypatch)
    writer = p.f.approval_store._authorizations
    assert writer is not None
    before = p.f.blobs.writes
    with pytest.raises(IdempotencyConflict):
        await writer.prepare(p.envelope)
    assert p.f.blobs.writes == before


async def test_initial_command_cannot_change_between_iam_and_transaction_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await approval_authorization_fixture(monkeypatch, produce=False)
    original, events, changed = p.f.scalar, len(p.f.usage_events), False

    async def scalar(query: Any) -> Any:
        nonlocal changed
        row = await original(query)
        if query.column_descriptions[0]["entity"] is TaskCommand and not changed:
            # _command returns this object; mutation at the subsequent locked reread.
            changed = True
        elif query.column_descriptions[0]["entity"] is TaskCommand:
            row.payload = {**row.payload, "reason": "changed after original IAM"}
        return row

    monkeypatch.setattr(p.f, "scalar", scalar)
    with pytest.raises(InvalidMutation, match="before its original IAM"):
        await p.produce()
    assert_uncommitted(p, events)


async def test_actual_sources_refresh_and_task_lock_precedes_round_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await approval_authorization_fixture(monkeypatch, produce=False)
    original, queries = p.f.scalar, []

    async def scalar(query: Any) -> Any:
        model = query.column_descriptions[0]["entity"]
        if model in {Task, TaskCommand, Approval, ApprovalRound, Principal}:
            queries.append(
                (
                    model,
                    query._for_update_arg is not None,
                    bool(query.get_execution_options().get("populate_existing")),
                )
            )
        return await original(query)

    monkeypatch.setattr(p.f, "scalar", scalar)
    await p.produce()
    locks = [model for model, locked, _ in queries if locked]
    assert locks.index(Task) < locks.index(ApprovalRound)
    assert all(refreshed for _, locked, refreshed in queries if locked)
    for model in (Task, TaskCommand, Approval, ApprovalRound, Principal):
        assert sum(kind is model and refresh for kind, _, refresh in queries) >= 3


async def test_evidence_read_owner_rule_does_not_claim_collector_owns_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await approval_authorization_fixture(monkeypatch, produce=False)
    original, events = p.iam.load, len(p.f.usage_events)

    async def load(**kwargs: Any) -> AuthorizationSnapshot:
        snapshot = await original(**kwargs)
        if kwargs["principal_id"] != p.f.collector.principal_id:
            return snapshot
        grant = snapshot.grants[0]
        actions = tuple(a for a in grant.actions if a != "evidence:read")
        remaining = replace(
            grant,
            actions=actions,
            checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
        )
        conditions = {"resource_owner": "actor"}
        owner = PolicyGrant(
            uuid4(),
            1,
            "allow",
            ("evidence:read",),
            conditions,
            1,
            policy_checksum(effect="allow", actions=("evidence:read",), conditions=conditions),
            grant.scope_type,
        )
        return replace(snapshot, grants=(remaining, owner))

    monkeypatch.setattr(p.iam, "load", load)
    with pytest.raises(AuthorizationDenied):
        await p.produce()
    assert_uncommitted(p, events)
