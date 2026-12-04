"""Actual API/service/recorded-plan code with explicit SQL/IAM/blob/registry doubles."""

import pytest
from fastapi.testclient import TestClient
from gridcrew_api import create_app
from gridcrew_api.app import _platform_subject

from apps.api.tests.test_app import FakeRuntime, settings
from tests.fixtures.m3_approval_review import ApprovalReviewFixture


async def test_private_review_http_is_no_store_and_decision_binds_exact_seen_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    runtime = FakeRuntime()
    runtime.task_commands = f.review_service
    app = create_app(settings(), runtime_override=runtime)
    app.dependency_overrides[_platform_subject] = lambda: f.viewer
    path = f"/api/v1/approvals/{f.frame.approval_id}/rounds/1"
    with TestClient(app) as client:
        review = client.get(path + "/agent-subject")
        assert review.status_code == 200
        assert review.headers["cache-control"] == "no-store" and review.headers["vary"] == "Cookie"
        assert review.json()["subject_digest"] == f.frame.subject_digest
        assert "candidate_b64" not in review.text and "object_key" not in review.text
        decision = client.post(
            path + "/decisions",
            json={
                "command_id": "00000000-0000-0000-0000-000000000007",
                "decision": "approved",
                "reason": "Synthetic HTTP review",
                "expected_subject_digest": review.json()["subject_digest"],
            },
        )
        assert decision.status_code == 202 and decision.json()["phase"] == "persisted"
    assert len(f.review_command_values) == 1 and not f.decisions


@pytest.mark.parametrize(
    "change",
    ["revoked", "missing_digest", "wrong_digest", "bad_digest", "round_zero", "invalid_facts"],
)
async def test_review_and_command_http_fail_closed_without_enqueuing(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    runtime = FakeRuntime()
    runtime.task_commands = f.review_service
    app = create_app(settings(), runtime_override=runtime)
    app.dependency_overrides[_platform_subject] = lambda: f.viewer
    path = f"/api/v1/approvals/{f.frame.approval_id}/rounds/1"
    payload: dict[str, object] = {
        "command_id": "00000000-0000-0000-0000-000000000007",
        "decision": "approved",
        "reason": "Synthetic invalid HTTP review",
    }
    with TestClient(app) as client:
        if change == "revoked":
            f.control_authorization.denied_action = "artifact:download"
            result = client.get(path + "/agent-subject")
            assert result.status_code == 403 and "parameters" not in result.json()
        elif change == "round_zero":
            result = client.get(path.replace("/rounds/1", "/rounds/0") + "/agent-subject")
            assert result.status_code == 422
        elif change == "invalid_facts":
            op = next(iter(f.subject_operations.values()))
            op.external_receipt = {"invalid": "synthetic private data"}
            result = client.get(path + "/agent-subject")
            assert result.status_code == 422
            assert "synthetic private data" not in result.text
        else:
            if change != "missing_digest":
                payload["expected_subject_digest"] = (
                    "f" * 64 if change == "wrong_digest" else "invalid"
                )
            result = client.post(path + "/decisions", json=payload)
            assert result.status_code == (409 if change == "wrong_digest" else 422)
    assert not f.review_command_values and not f.decisions
