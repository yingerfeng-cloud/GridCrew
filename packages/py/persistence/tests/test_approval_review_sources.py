"""Private review reads recorded facts under current rights, without native/LLM execution."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceNotFound
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalDocument
from gridcrew_domain import ActorType
from gridcrew_persistence import task_approval_reviews as review_module
from pydantic import ValidationError

from tests.fixtures.m3_approval_review import ApprovalReviewFixture


async def test_human_can_review_exact_recorded_parameters_and_source_versions_without_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    before = (
        f.blobs.reads,
        f.blobs.writes,
        len(f.subject_operations),
        len(f.decisions),
        len(f.usage_events),
    )
    result = await f.reviews.read(f.viewer, f.frame.approval_id, 1)
    assert result.subject_digest == f.frame.subject_digest and result.input_status == "current"
    assert result.parameters[0].step_key == result.subject.steps[0].step_key
    assert result.sources[0].title == "合成审批资料 0"
    assert (
        f.blobs.reads,
        f.blobs.writes,
        len(f.subject_operations),
        len(f.decisions),
        len(f.usage_events),
    ) == before
    assert (
        "candidate_b64" not in result.model_dump_json()
        and "object_key" not in result.model_dump_json()
    )


@pytest.mark.parametrize(
    "action",
    [
        "approval:read",
        "task:read",
        "employee_release:read",
        "skill:read",
        "tool:read",
        "artifact:read",
        "artifact:download",
        "evidence:read",
    ],
)
async def test_current_read_revocation_does_not_disclose_parameters_or_create_a_command(
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    f.control_authorization.denied_action = action
    with pytest.raises(AuthorizationDenied):
        await f.reviews.read(f.viewer, f.frame.approval_id, 1)
    assert not f.commands and not f.decisions


async def test_non_assignee_does_not_read_protected_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    with pytest.raises(ResourceNotFound):
        await f.reviews.read(replace(f.viewer, principal_id=uuid4()), f.frame.approval_id, 1)


@pytest.mark.parametrize("actor", [ActorType.SERVICE, ActorType.DIGITAL_EMPLOYEE])
async def test_review_requires_the_assigned_human_not_a_service_actor(
    monkeypatch: pytest.MonkeyPatch,
    actor: ActorType,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    with pytest.raises(AuthorizationDenied):
        await f.reviews.read(replace(f.viewer, actor_type=actor), f.frame.approval_id, 1)


async def test_historical_subject_read_is_independent_of_native_or_provider_availability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    f.subject_native_denied = f.round_native_denied = True
    before = f.subject_native_calls, f.round_native_calls, f.blobs.reads, f.blobs.writes
    f.rounds[f.frame.approval_id, 1].status_view = "approved"
    result = await f.reviews.read(f.viewer, f.frame.approval_id, 1)
    assert result.subject_digest == f.frame.subject_digest
    assert before == (f.subject_native_calls, f.round_native_calls, f.blobs.reads, f.blobs.writes)


async def test_new_input_is_reported_as_superseded_without_rewriting_recorded_subject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    monkeypatch.setattr(
        review_module,
        "_latest_revision",
        AsyncMock(
            return_value=SimpleNamespace(id=uuid4(), input_digest="f" * 64),
        ),
    )
    result = await f.reviews.read(f.viewer, f.frame.approval_id, 1)
    assert result.input_status == "superseded"
    assert result.subject.input_digest == f.frame.input_digest


@pytest.mark.parametrize(
    "change",
    [
        "round_digest",
        "parameters",
        "operation_state",
        "input_assignment",
        "source_scope",
        "source_scan",
        "evidence",
    ],
)
async def test_review_fails_closed_for_changed_protected_facts(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    op = next(iter(f.subject_operations.values()))
    if change == "round_digest":
        f.rounds[f.frame.approval_id, 1].subject_digest = "f" * 64
    elif change == "parameters":
        body = TaskAgentApprovalDocument.model_validate(op.external_receipt).model_dump(mode="json")
        op.external_receipt = {
            **body,
            "parameters": [
                {**body["parameters"][0], "parameters_json": "{}"},
            ],
        }
    elif change == "operation_state":
        op.state = "pending"
    elif change == "input_assignment":
        f.task.input_manifest = {**f.task.input_manifest, "approver_principal_id": str(uuid4())}
    elif change == "source_scope":
        next(iter(f.artifact_rows.values())).workspace_id = uuid4()
    elif change == "source_scan":
        next(iter(f.artifact_versions.values())).scan_status = "infected"
    else:
        candidate = f.decision_request.cognition.decision
        assert candidate is not None
        f.evidence[candidate.evidence_id].verification_status = "unverified"
    with pytest.raises((InvalidMutation, AuthorizationDenied, ValidationError)):
        await f.reviews.read(f.viewer, f.frame.approval_id, 1)
    assert not f.review_command_values and not f.decisions


async def test_permission_revoked_during_dependency_lookup_is_rechecked_before_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    original = f.d.registry.get_version.side_effect

    async def revoke(*args: object):  # type: ignore[no-untyped-def]
        version = await original(*args)
        f.control_authorization.denied_action = "approval:read"
        return version

    f.d.registry.get_version.side_effect = revoke
    with pytest.raises(AuthorizationDenied):
        await f.reviews.read(f.viewer, f.frame.approval_id, 1)


async def test_disabled_transitive_tool_blocks_approval_of_an_active_selected_skill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalReviewFixture.review(monkeypatch)
    original = f.d.registry.get_object.side_effect

    async def tool_disabled(*args: object):  # type: ignore[no-untyped-def]
        obj = await original(*args)
        if obj.id == f.d.tool.object_id:
            obj.status = "disabled"
        return obj

    f.d.registry.get_object.side_effect = tool_disabled
    result = await f.reviews.read(f.viewer, f.frame.approval_id, 1)
    assert result.capabilities[0].status == "disabled"
