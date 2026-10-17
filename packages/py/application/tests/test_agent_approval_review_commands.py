"""Real human command service and recorded-plan reader; SQL/IAM/registry are doubles."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceConflict
from gridcrew_contracts.task_agent_approval_review import TaskAgentApprovalReview
from gridcrew_contracts.task_commands import SubmitApprovalDecisionRequest
from gridcrew_persistence import task_approval_reviews as review_module

from tests.fixtures.m3_approval_review import ApprovalReviewFixture


async def test_reviewed_agent_command_persists_exact_subject_actor_and_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    command_id = uuid4()
    result = await f.review_service.submit_approval_decision(
        f.viewer,
        approval_id=f.frame.approval_id,
        round=1,
        command_id=command_id,
        decision_kind="approved",
        conditions=None,
        reason="Synthetic recorded-plan approval",
        expected_subject_digest=f.frame.subject_digest,
    )
    assert result.phase == "persisted" and result.command_id == command_id
    assert len(f.review_command_values) == 1 and not f.decisions
    values = f.review_command_values[0]
    assert values["target_approval_round"] == 1
    assert values["payload"]["subject_digest"] == f.frame.subject_digest
    assert values["context"].principal_id == f.viewer.principal_id


@pytest.mark.parametrize(
    "change",
    ["missing", "mismatch", "superseded", "risk", "disabled", "read_denied", "decide_denied"],
)
async def test_agent_command_does_not_enqueue_on_stale_or_unreviewable_subject(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    digest: str | None = f.frame.subject_digest
    if change == "missing":
        digest = None
    elif change == "mismatch":
        digest = "f" * 64
    elif change == "superseded":
        monkeypatch.setattr(
            review_module,
            "_latest_revision",
            AsyncMock(
                return_value=SimpleNamespace(id=uuid4(), input_digest="f" * 64),
            ),
        )
    elif change == "risk":
        f.task.risk_level = "high"
    elif change == "disabled":
        f.d.status = "disabled"
    else:
        f.control_authorization.denied_action = (
            "artifact:download" if change == "read_denied" else "approval:decide"
        )
    with pytest.raises((InvalidMutation, ResourceConflict, AuthorizationDenied)):
        await f.review_service.submit_approval_decision(
            f.viewer,
            approval_id=f.frame.approval_id,
            round=1,
            command_id=uuid4(),
            decision_kind="approved",
            conditions=None,
            reason="Synthetic stale review",
            expected_subject_digest=digest,
        )
    assert not f.review_command_values and not f.decisions


def test_legacy_m2_request_omits_optional_digest_to_preserve_wire_shape() -> None:
    request = SubmitApprovalDecisionRequest(
        command_id=uuid4(),
        decision="approved",
        reason="Legacy acceptance",
    )
    assert "expected_subject_digest" not in request.model_dump(mode="json")


async def test_decide_permission_revoked_after_review_cannot_persist_a_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    original = f.reviews.read

    async def revoke(*args: object) -> TaskAgentApprovalReview:
        value = await original(*args)  # type: ignore[arg-type]
        f.control_authorization.denied_action = "approval:decide"
        return value

    monkeypatch.setattr(f.reviews, "read", revoke)
    with pytest.raises(AuthorizationDenied):
        await f.review_service.submit_approval_decision(
            f.viewer,
            approval_id=f.frame.approval_id,
            round=1,
            command_id=uuid4(),
            decision_kind="approved",
            conditions=None,
            reason="Synthetic late revocation",
            expected_subject_digest=f.frame.subject_digest,
        )
    assert not f.review_command_values
