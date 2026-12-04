"""Complete SQL software inventory over real human-decision authorization producers.

No parent History is fabricated here: the closed native port has no applied child
reference. Its complete SQL observations therefore remain partial and unknown.
"""

import hashlib
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_approval_authorizations import (
    approval_authorization_violation,
    approval_native_source_checksum,
)
from gridcrew_contracts.approval_authorizations import (
    HumanDecision,
    approval_authorization_bytes,
    approval_authorization_checksum,
    approval_authorization_key,
)
from gridcrew_contracts.evaluation_approval_authorizations import (
    HistoricalApprovalAuthorizationSources,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.task_commands import ApprovalCommandMessage
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_approval_authorization_reads import approval_authorization_read_fixture


@pytest.mark.parametrize(
    "decision", ["approved", "conditionally_approved", "rejected", "changes_requested"]
)
async def test_all_accepted_human_outcomes_have_allowed_original_checks(
    monkeypatch: pytest.MonkeyPatch, decision: HumanDecision
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch, decision=decision)
    result = await x.read()
    assert len(result.approval_ids) == len(result.rounds) == len(result.commands) == 1
    row, command = result.rounds[0], result.commands[0]
    assert row.outcome is not None and row.outcome.decision == decision
    assert row.native_decision_binding == "not_established"
    assert command.authorization is not None
    assert command.authorization.check_count == command.authorization.replayed_check_count == 3
    assert command.authorization.violations == ()
    assert (
        result.full_native_decision_coverage == result.full_privacy_and_scope == "not_established"
    )
    native = x.native.model_copy(update={"approval_authorizations": result})
    assert approval_authorization_violation(native) is False


async def test_open_round_without_commands_is_enumerated_without_fabricating_a_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch, produce=False)
    x.producer.f.commands.clear()  # No human request has reached the SQL software port.
    result = await x.read()
    assert len(result.rounds) == 1 and not result.commands
    assert result.rounds[0].outcome is None


async def test_rejected_duplicate_command_is_retained_beside_the_winning_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch)
    f = x.producer.f
    command = f.command("rejected")
    response = await f.approval_store.decide(
        ApprovalCommandMessage(
            tenant_id=f.task.tenant_id,
            task_id=f.task.id,
            approval_id=f.frame.approval_id,
            command_id=command.command_id,
            round=f.frame.round,
        ),
        workflow_id=f.frame.child_workflow_id,
        run_id="synthetic-child-run",
    )
    assert response.phase == "rejected"
    result = await x.read()
    assert len(result.commands) == len(result.rounds[0].command_ids) == 2
    duplicate = next(c for c in result.commands if c.command_id == command.command_id)
    assert duplicate.authorization is None
    assert duplicate.receipts[-1].phase == "rejected"


async def test_temporal_timer_is_enumerated_without_treating_false_as_human_denial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch, produce=False)
    f = x.producer.f
    f.commands.clear()
    outcome = await f.approval_store.timeout(
        f.frame, workflow_id=f.frame.child_workflow_id, run_id="synthetic-child-run"
    )
    assert outcome.decision == "timed_out"
    assert f.decisions[0].authorization_result["allowed"] is False
    result = await x.read()
    assert result.commands[0].command_type == "approval_timeout"
    assert result.commands[0].authorization is None
    assert not approval_authorization_violation(
        x.native.model_copy(update={"approval_authorizations": result})
    )


async def test_legacy_decision_without_marker_and_original_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch)
    evidence = x.producer.evidence
    decision = x.producer.decision
    decision.authorization_result = {
        key: value
        for key, value in decision.authorization_result.items()
        if key != "original_authorization"
    }
    del x.producer.f.evidence[evidence.id]
    result = await x.read()
    assert result.commands[0].authorization is None
    assert result.full_privacy_and_scope == "not_established"


@pytest.mark.parametrize("damage", ["missing_receipt", "receipt_gap", "orphan_decision"])
async def test_incomplete_database_inventory_is_rejected(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch)
    if damage == "missing_receipt":
        x.producer.f.command_receipts.clear()
    elif damage == "receipt_gap":
        x.producer.f.command_receipts[0].receipt_sequence += 1
    else:
        x.producer.decision.command_id = uuid4()
    with pytest.raises((ValueError, InvalidMutation)):
        await x.read()


@pytest.mark.parametrize("damage", ["round", "command", "approval", "closure", "completion"])
async def test_serialized_inventory_cannot_duplicate_or_drop_relationships(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch)
    result = await x.read()
    data = result.model_dump()
    if damage == "round":
        data["rounds"] *= 2
    elif damage == "command":
        data["commands"] *= 2
    elif damage == "approval":
        data["approval_ids"] *= 2
    elif damage == "closure":
        data["rounds"][0]["command_ids"] = ()
    else:
        for receipt in data["commands"][0]["receipts"]:
            receipt["phase"] = "rejected"
    with pytest.raises(ValueError):
        HistoricalApprovalAuthorizationSources.model_validate(data)


async def test_unknown_native_binding_cannot_convert_a_replay_denial_into_case_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch)
    result = await x.read()
    command = result.commands[0]
    assert command.authorization is not None
    # Pure negative consumer attack, not a new producer claim of allowed checks.
    result = result.model_copy(
        update={
            "commands": (
                command.model_copy(
                    update={
                        "authorization": command.authorization.model_copy(
                            update={"violations": ("original_action_denied",)}
                        )
                    }
                ),
            )
        }
    )
    native = x.native.model_copy(update={"approval_authorizations": result})
    assert not approval_authorization_violation(native)
    forged = result.model_copy(
        update={
            "rounds": (
                result.rounds[0].model_copy(
                    update={"native_decision_binding": "parent_execution_reference"}
                ),
            )
        }
    )
    with pytest.raises(InvalidMutation, match="actual parent"):
        approval_authorization_violation(
            native.model_copy(update={"approval_authorizations": forged})
        )


async def test_legacy_native_archive_shape_and_dynamic_collection_time_remain_compatible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import timedelta

    x = await approval_authorization_read_fixture(monkeypatch)
    old = x.native.model_dump(mode="json")
    assert "approval_authorizations" not in old
    restored = EvaluationCaseNativeSources.model_validate(old)
    assert restored.model_dump(mode="json") == old
    run = restored.runs[0]
    later = restored.model_copy(
        update={
            "runs": (
                run.model_copy(update={"observed_at": run.observed_at + timedelta(seconds=1)}),
            )
        }
    )
    assert approval_native_source_checksum(restored) == approval_native_source_checksum(later)


@pytest.mark.parametrize("field", ["executor", "requester", "input_digest", "manifest"])
async def test_self_consistent_private_sources_cannot_replace_fixed_original_task_facts(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    from gridcrew_application.historical_approval_authorization import (
        original_approval_decision_authorization_violations,
    )

    x = await approval_authorization_read_fixture(monkeypatch)
    producer = x.producer
    envelope, document, evidence = producer.envelope, producer.document, producer.evidence
    source = envelope.sources
    if field == "executor":
        replacement = uuid4()
        keys = {}
        snapshots = {}
        for key, snapshot in envelope.final.snapshots.items():
            if snapshot.actor.principal_id == source.execution_principal_id:
                snapshot = snapshot.model_copy(
                    update={
                        "actor": snapshot.actor.model_copy(update={"principal_id": replacement})
                    }
                )
            digest = payload_checksum(snapshot.model_dump(mode="json"))
            keys[key] = digest
            snapshots[digest] = snapshot
        final = envelope.final.model_copy(
            update={
                "snapshots": snapshots,
                "checks": tuple(
                    check.model_copy(update={"snapshot_checksum": keys[check.snapshot_checksum]})
                    for check in envelope.final.checks
                ),
            }
        )
        envelope = envelope.model_copy(update={"final": final})
        source = source.model_copy(update={"execution_principal_id": replacement})
    elif field == "requester":
        source = source.model_copy(update={"requester_principal_id": uuid4()})
    else:
        name = "task_input_digest" if field == "input_digest" else "task_input_manifest_checksum"
        source = source.model_copy(update={name: "f" * 64})
    envelope = envelope.model_copy(update={"sources": source})
    # An internally consistent witness is insufficient without independent SQL.
    assert (
        original_approval_decision_authorization_violations(
            envelope,
            message=envelope.message,
            command_checksum=document.command_checksum,
            outcome_checksum=document.outcome_checksum,
            source_checksum=approval_authorization_checksum(source),
        )
        == ()
    )
    raw = approval_authorization_bytes(envelope)
    document = document.model_copy(
        update={
            "body_checksum": hashlib.sha256(raw).hexdigest(),
            "body_bytes": len(raw),
            "source_checksum": approval_authorization_checksum(source),
        }
    )
    document = document.model_copy(
        update={"object_key": approval_authorization_key("test", document)}
    )
    x.blobs.put_bytes(
        document.object_key,
        raw,
        media_type="application/octet-stream",
        checksum=document.body_checksum,
    )
    evidence.verification_details = document.model_dump(mode="json")
    evidence.checksum = approval_authorization_checksum(document)
    stored = dict(producer.decision.authorization_result)
    binding = stored["original_authorization"]
    assert isinstance(binding, dict)
    stored["original_authorization"] = {
        **binding,
        "evidence_checksum": evidence.checksum,
    }
    producer.decision.authorization_result = stored
    with pytest.raises(InvalidMutation, match="original sources"):
        await x.read()
