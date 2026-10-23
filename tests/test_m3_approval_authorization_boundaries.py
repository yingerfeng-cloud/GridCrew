"""Independent privacy boundaries around actual accepted human decisions.

SQL, native execution and private blobs are explicit software ports. No original
service or model is contacted, and encoded payloads are not a live History claim.
"""

import json
from dataclasses import replace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationSnapshot,
    InvalidMutation,
    policy_checksum,
)
from gridcrew_contracts.approval_authorizations import (
    APPROVAL_AUTHORIZATION_KIND,
    HumanDecision,
)
from gridcrew_persistence.models import AuditEvent, Evidence, OutboxEvent
from gridcrew_temporal_workflows import DATA_CONVERTER

from tests.fixtures.m3_approval_authorization_reads import approval_authorization_read_fixture
from tests.fixtures.m3_approval_authorizations import approval_authorization_fixture


def assert_no_private_iam(value: str, fixture: Any) -> None:
    """Business approval conditions and audit policy versions remain legitimate."""
    for field in (
        '"snapshots"',
        '"grants"',
        '"snapshot_checksum"',
        '"membership_id"',
        '"evaluator_checksum"',
        '"object_key"',
        "gridcrew.approval.decision-authorization-envelope.v1",
        "gridcrew.approval.decision-authorization-reference.v1",
    ):
        assert field not in value
    assert fixture.document.object_key not in value
    for captured in (fixture.envelope.initial, fixture.envelope.final):
        for snapshot in captured.snapshots.values():
            assert str(snapshot.actor.membership_id) not in value


@pytest.mark.parametrize(
    "decision", ["approved", "rejected", "changes_requested", "conditionally_approved"]
)
async def test_private_iam_never_enters_decision_result_audit_outbox_or_temporal_payload(
    monkeypatch: pytest.MonkeyPatch, decision: HumanDecision
) -> None:
    f = await approval_authorization_fixture(monkeypatch, decision=decision)
    assert f.decision.decision == decision
    assert f.envelope.outcome.decision == decision
    assert f.evidence.source_kind == APPROVAL_AUTHORIZATION_KIND
    assert f.envelope.initial.checks and f.envelope.final.checks
    events = [
        row
        for row in f.f.usage_events
        if (
            isinstance(row, AuditEvent)
            and row.action == "approval:decide"
            and row.object_id == f.message.approval_id
        )
        or (
            isinstance(row, OutboxEvent)
            and row.event_type == "gridcrew.approval.decision.v1"
            and row.aggregate_id == f.message.approval_id
        )
    ]
    assert sum(isinstance(row, AuditEvent) for row in events) == 1
    assert sum(isinstance(row, OutboxEvent) for row in events) == 1
    for row in events:
        body = {column.name: getattr(row, column.name) for column in row.__table__.columns}
        assert_no_private_iam(json.dumps(body, default=str), f)
    assert f.outcome is not None
    assert_no_private_iam(f.outcome.model_dump_json(), f)
    result = await f.f.approval_store.decide(
        f.message, workflow_id=f.f.frame.child_workflow_id, run_id="synthetic-child-run"
    )
    assert result.approval_outcome == f.outcome
    assert_no_private_iam(result.model_dump_json(), f)
    assert_no_private_iam(json.dumps(f.command.payload), f)
    for receipt in f.f.command_receipts:
        assert_no_private_iam(json.dumps(receipt.result_summary), f)
    # Exercise the production codec used by Workflow/Activity payloads, without
    # starting Temporal or substituting this for an actual raw-History witness.
    for payload in await DATA_CONVERTER.encode([f.message, f.outcome, result]):
        assert_no_private_iam(payload.data.decode(), f)


async def test_temporal_timeout_never_claims_a_human_original_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await approval_authorization_fixture(monkeypatch, produce=False)
    before = dict(f.f.blobs.data)
    outcome = await f.f.approval_store.timeout(
        f.f.frame,
        workflow_id=f.f.frame.child_workflow_id,
        run_id="synthetic-child-run",
    )
    assert outcome.decision == "timed_out"
    assert len(f.f.decisions) == 1
    decision = f.f.decisions[0]
    assert decision.authorization_result == {"source": "temporal_timer", "allowed": False}
    assert not any(row.source_kind == APPROVAL_AUTHORIZATION_KIND for row in f.f.evidence.values())
    assert f.f.blobs.data == before
    repeated = await f.f.approval_store.timeout(
        f.f.frame,
        workflow_id=f.f.frame.child_workflow_id,
        run_id="synthetic-child-run",
    )
    assert repeated == outcome and len(f.f.decisions) == 1


@pytest.mark.parametrize("changed", ["actor", "scope", "round", "command", "subject"])
async def test_archiving_cannot_make_a_changed_human_decision_eligible(
    monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    f = await approval_authorization_fixture(monkeypatch, produce=False)
    original_put = f.f.blobs.put_bytes
    archived = 0
    events_before = len(f.f.usage_events)

    def archive_then_change(key: str, content: bytes, **kwargs: Any) -> None:
        nonlocal archived
        original_put(key, content, **kwargs)
        if "/approval-authorizations/" not in key:
            return
        archived += 1
        if changed == "actor":
            f.command.actor_id = uuid4()
        elif changed == "scope":
            f.f.task.workspace_id = uuid4()
        elif changed == "round":
            f.f.rounds[f.message.approval_id, f.message.round].round += 1
        elif changed == "command":
            f.command.payload = {**f.command.payload, "reason": "Changed after private archival"}
        else:
            f.f.rounds[f.message.approval_id, f.message.round].subject_digest = "f" * 64

    monkeypatch.setattr(f.f.blobs, "put_bytes", archive_then_change)
    with pytest.raises((InvalidMutation, AuthorizationDenied, ValueError)):
        await f.produce()
    assert archived == 1
    assert not f.f.decisions and not f.f.command_receipts
    assert len(f.f.usage_events) == events_before
    assert not any(row.source_kind == APPROVAL_AUTHORIZATION_KIND for row in f.f.evidence.values())


async def test_original_approver_revocation_and_current_owner_do_not_rewrite_past_iam(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch)
    p = x.producer
    actor = p.command.actor_id
    p.f.principals[actor].status = "disabled"
    p.f.task.owner_principal_id = uuid4()
    original = p.iam.load

    async def now_disabled(**kwargs: Any) -> AuthorizationSnapshot | None:
        value = cast(AuthorizationSnapshot | None, await original(**kwargs))
        if value is not None and kwargs["principal_id"] == actor:
            return replace(value, grants=())
        return value

    monkeypatch.setattr(p.iam, "load", now_disabled)
    result = await x.read()
    assert len(result.commands) == 1
    history = result.commands[0].authorization
    assert history is not None and history.verification == "original_checks_replayed"
    assert not history.violations
    assert history.full_privacy_and_scope == "not_established"
    assert result.full_native_decision_coverage == "not_established"
    assert result.full_privacy_and_scope == "not_established"


@pytest.mark.parametrize(
    "action", ["task:read", "execution:read", "approval:read", "evidence:read"]
)
@pytest.mark.parametrize("when", ["before", "after_head", "after_get"])
async def test_original_allow_never_substitutes_for_current_history_read_permission(
    monkeypatch: pytest.MonkeyPatch, action: str, when: str
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch)
    p, blocked = x.producer, when == "before"
    original_load, original_head, original_get = p.iam.load, x.blobs.head, x.blobs.get_bytes_bounded
    gets = 0

    async def current_grants(**kwargs: Any) -> AuthorizationSnapshot | None:
        snapshot = cast(AuthorizationSnapshot | None, await original_load(**kwargs))
        if snapshot is None or not blocked or kwargs["principal_id"] != x.subject.principal_id:
            return snapshot
        grants = []
        for grant in snapshot.grants:
            actions = tuple(item for item in grant.actions if item != action)
            if actions:
                grants.append(
                    replace(
                        grant,
                        actions=actions,
                        checksum=policy_checksum(
                            effect=grant.effect,
                            actions=actions,
                            conditions=grant.conditions,
                            schema_version=grant.schema_version,
                        ),
                    )
                )
        return replace(snapshot, grants=tuple(grants))

    def head(key: str) -> Any:
        nonlocal blocked
        value = original_head(key)
        if when == "after_head":
            blocked = True
        return value

    def get(key: str, bound: int) -> bytes:
        nonlocal blocked, gets
        gets += 1
        value = cast(bytes, original_get(key, bound))
        if when == "after_get":
            blocked = True
        return value

    monkeypatch.setattr(p.iam, "load", current_grants)
    monkeypatch.setattr(x.blobs, "head", head)
    monkeypatch.setattr(x.blobs, "get_bytes_bounded", get)
    with pytest.raises(AuthorizationDenied):
        await x.read()
    assert gets == (1 if when == "after_get" else 0)


async def test_evidence_permission_revoked_during_final_inventory_cannot_return_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch)
    evidence_queries = 0
    original = x.blobs.get_bytes_bounded
    gets = 0

    def revoke_during_final_inventory(model: Any, _: dict[str, Any]) -> None:
        nonlocal evidence_queries
        if model is Evidence:
            evidence_queries += 1
            if evidence_queries == 2:
                x.producer.f.control_authorization.denied_action = "evidence:read"

    def get(key: str, bound: int) -> bytes:
        nonlocal gets
        gets += 1
        return cast(bytes, original(key, bound))

    x.rows.on_query = revoke_during_final_inventory
    monkeypatch.setattr(x.blobs, "get_bytes_bounded", get)
    with pytest.raises(AuthorizationDenied):
        await x.read()
    assert evidence_queries == 2 and gets == 1


async def test_original_execution_actor_cannot_be_the_independent_approval_collector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch)
    p = x.producer
    assert p.source.execution_principal_id is not None
    assert p.evidence.actor_id != p.source.execution_principal_id
    p.evidence.actor_id = p.source.execution_principal_id
    with pytest.raises(InvalidMutation):
        await x.read()


@pytest.mark.parametrize("marked", [False, True])
async def test_missing_original_is_unknown_only_for_unmarked_legacy_decisions(
    monkeypatch: pytest.MonkeyPatch, marked: bool
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch)
    p = x.producer
    del p.f.evidence[p.evidence.id]
    if not marked:
        p.decision.authorization_result = {
            key: value
            for key, value in p.decision.authorization_result.items()
            if key != "original_authorization"
        }
    original = x.blobs.get_bytes_bounded
    gets = 0

    def get(key: str, bound: int) -> bytes:
        nonlocal gets
        gets += 1
        return cast(bytes, original(key, bound))

    monkeypatch.setattr(x.blobs, "get_bytes_bounded", get)
    if marked:
        with pytest.raises(InvalidMutation):
            await x.read()
    else:
        result = await x.read()
        assert result.commands[0].authorization is None
        assert result.full_privacy_and_scope == "not_established"
    assert gets == 0


@pytest.mark.parametrize(
    ("when", "changed"),
    [
        (when, changed)
        for when in ("before", "after_get")
        for changed in (
            "actor",
            "scope",
            "command",
            "round",
            "subject",
            "source",
            "kind",
            "binding",
            "header",
        )
        if (when, changed) != ("before", "header")
    ],
)
async def test_original_approval_sources_cannot_be_replaced_or_changed_during_reads(
    monkeypatch: pytest.MonkeyPatch, changed: str, when: str
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch)
    p, evidence = x.producer, x.producer.evidence
    row = p.f.rounds[p.message.approval_id, p.message.round]

    def change() -> None:
        if changed == "actor":
            p.command.actor_id = uuid4()
        elif changed == "scope":
            p.f.task.workspace_id = uuid4()
        elif changed == "command":
            p.command.payload = {**p.command.payload, "reason": "Changed original command"}
        elif changed == "round":
            row.round += 1
        elif changed == "subject":
            row.subject_digest = "f" * 64
        elif changed == "source":
            evidence.source = "synthetic.other.source"
        elif changed == "kind":
            evidence.source_kind = "synthetic_other_kind"
        elif changed == "binding":
            evidence.service_or_model_version = "synthetic.other.binding"
        else:
            evidence.trace_id = "synthetic.changed.original.header"

    if when == "before":
        change()
    else:
        original = x.blobs.get_bytes_bounded

        def get(key: str, bound: int) -> bytes:
            value = cast(bytes, original(key, bound))
            change()
            return value

        monkeypatch.setattr(x.blobs, "get_bytes_bounded", get)
    with pytest.raises((InvalidMutation, AuthorizationDenied, ValueError)):
        await x.read()
