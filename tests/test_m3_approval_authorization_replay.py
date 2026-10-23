"""Actual accepted human IAM, followed by independent historical replay attacks."""

import asyncio
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.historical_approval_authorization import (
    original_approval_decision_authorization_violations,
)
from gridcrew_contracts.approval_authorizations import (
    ApprovalDecisionAuthorizationDocument,
    ApprovalDecisionAuthorizationEnvelope,
    approval_authorization_checksum,
    approval_authorization_identity,
)
from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope
from gridcrew_contracts.task_commands import ApprovalCommandMessage
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_approval_round import ApprovalRoundFixture


@pytest.fixture(scope="module")
def accepted() -> ApprovalDecisionAuthorizationEnvelope:
    async def produce() -> ApprovalDecisionAuthorizationEnvelope:
        with pytest.MonkeyPatch.context() as monkeypatch:
            f = await ApprovalRoundFixture.create(monkeypatch)
            await f.open_round()
            command = f.command()
            message = ApprovalCommandMessage(
                tenant_id=f.task.tenant_id,
                task_id=f.task.id,
                approval_id=f.frame.approval_id,
                command_id=command.command_id,
                round=f.frame.round,
            )
            result = await f.approval_store.decide(
                message, workflow_id=f.frame.child_workflow_id, run_id="synthetic-child-run"
            )
            assert result.phase == "completed"
            evidence = f.evidence[approval_authorization_identity(command.command_id)]
            doc = ApprovalDecisionAuthorizationDocument.model_validate(
                evidence.verification_details
            )
            return ApprovalDecisionAuthorizationEnvelope.model_validate_json(
                f.blobs.data[doc.object_key]
            )

    return asyncio.run(produce())


def replay(
    envelope: ApprovalDecisionAuthorizationEnvelope,
    *,
    original: ApprovalDecisionAuthorizationEnvelope | None = None,
) -> tuple[str, ...] | None:
    binding = original or envelope
    return original_approval_decision_authorization_violations(
        envelope,
        message=binding.message,
        command_checksum=approval_authorization_checksum(binding.command),
        outcome_checksum=approval_authorization_checksum(binding.outcome),
        source_checksum=approval_authorization_checksum(binding.sources),
    )


def with_check(
    envelope: ApprovalDecisionAuthorizationEnvelope, stage: str, **change: object
) -> ApprovalDecisionAuthorizationEnvelope:
    iam = getattr(envelope, stage)
    checks = (*iam.checks[:-1], iam.checks[-1].model_copy(update=change))
    return envelope.model_copy(update={stage: iam.model_copy(update={"checks": checks})})


def test_actual_initial_and_final_checks_are_all_replayed(
    accepted: ApprovalDecisionAuthorizationEnvelope,
) -> None:
    assert len(accepted.initial.checks) == 1 and len(accepted.final.checks) == 2
    assert replay(accepted) == ()


def test_queued_task_version_is_distinct_from_decision_time(
    accepted: ApprovalDecisionAuthorizationEnvelope,
) -> None:
    later = accepted.model_copy(
        update={
            "sources": accepted.sources.model_copy(
                update={"task_version": accepted.command.expected_task_version + 1}
            )
        }
    )
    assert replay(later) == ()


@pytest.mark.parametrize("stage", ["initial", "final"])
@pytest.mark.parametrize(
    "change",
    [
        {"action": "approval:read"},
        {"resource_id": uuid4()},
        {"organization_id": uuid4()},
        {"origin": "final_action"},
        {"resource_status": "active"},
    ],
)
def test_required_actual_action_and_resource_cannot_be_substituted(
    accepted: ApprovalDecisionAuthorizationEnvelope, stage: str, change: dict[str, object]
) -> None:
    assert replay(with_check(accepted, stage, **change))


@pytest.mark.parametrize("stage", ["initial", "final"])
def test_explicit_original_denial_is_preserved(
    accepted: ApprovalDecisionAuthorizationEnvelope, stage: str
) -> None:
    assert "original_action_denied" in (replay(with_check(accepted, stage, allowed=False)) or ())


def test_missing_final_executor_is_not_complete(
    accepted: ApprovalDecisionAuthorizationEnvelope,
) -> None:
    check = accepted.final.checks[-1]
    final = accepted.final.model_copy(
        update={
            "checks": (check,),
            "snapshots": {
                check.snapshot_checksum: accepted.final.snapshots[check.snapshot_checksum]
            },
        }
    )
    assert "required_action_missing" in (replay(accepted.model_copy(update={"final": final})) or ())


@pytest.mark.parametrize(
    "change",
    [
        {"actor_type": "service"},
        {"authentication_method": "browser_session"},
        {"principal_id": uuid4()},
        {"tenant_id": uuid4()},
    ],
)
def test_original_human_actor_cannot_be_substituted(
    accepted: ApprovalDecisionAuthorizationEnvelope, change: dict[str, object]
) -> None:
    old = accepted.initial.checks[0]
    stored = accepted.initial.snapshots[old.snapshot_checksum]
    updated = stored.model_copy(update={"actor": stored.actor.model_copy(update=change)})
    digest = payload_checksum(updated.model_dump(mode="json"))
    initial = accepted.initial.model_copy(
        update={
            "snapshots": {digest: updated},
            "checks": (old.model_copy(update={"snapshot_checksum": digest}),),
        }
    )
    assert replay(accepted.model_copy(update={"initial": initial}))


@pytest.mark.parametrize("field", ["command_id", "approval_id", "task_id"])
def test_external_original_message_is_not_taken_from_private_body(
    accepted: ApprovalDecisionAuthorizationEnvelope, field: str
) -> None:
    changed = accepted.model_copy(
        update={"message": accepted.message.model_copy(update={field: uuid4()})}
    )
    with pytest.raises(InvalidMutation):
        replay(changed, original=accepted)


def test_unknown_evaluator_is_not_a_failed_or_allowed_decision(
    accepted: ApprovalDecisionAuthorizationEnvelope,
) -> None:
    changed = accepted.model_copy(
        update={
            stage: getattr(accepted, stage).model_copy(update={"evaluator_checksum": "f" * 64})
            for stage in ("initial", "final")
        }
    )
    assert replay(changed) is None
    assert replay(with_check(changed, "initial", allowed=False)) is None
    with pytest.raises(InvalidMutation):
        replay(with_check(changed, "initial", resource_id=uuid4()))


def test_outcome_and_original_command_remain_independently_bound(
    accepted: ApprovalDecisionAuthorizationEnvelope,
) -> None:
    changed = accepted.model_copy(
        update={"outcome": accepted.outcome.model_copy(update={"decision": "rejected"})}
    )
    with pytest.raises(InvalidMutation):
        replay(changed, original=accepted)


def test_capture_contract_rejects_excess_and_empty_checks(
    accepted: ApprovalDecisionAuthorizationEnvelope,
) -> None:
    with pytest.raises(ValueError):
        ApprovalDecisionAuthorizationEnvelope.model_validate(
            accepted.model_copy(update={"initial": accepted.final}).model_dump()
        )
    missing = accepted.final.model_copy(update={"checks": ()})
    with pytest.raises(ValueError):
        ModelAuthorizationEnvelope.model_validate(missing.model_dump())
