"""Explicit manual scope and legacy M2 JSON compatibility."""

from uuid import uuid4

import pytest
from gridcrew_application import ActorContext, AuthenticationMethod
from gridcrew_application.authorization import (
    AuthorizationRequest,
    ResourceScope,
    ScopeType,
)
from gridcrew_application.policy import (
    Action,
    AuthorizationSnapshot,
    PolicyGrant,
    evaluate,
    policy_checksum,
)
from gridcrew_contracts import CompensateTaskResult, TaskRecoveryCommandRequest
from gridcrew_contracts.task_publication_recovery import TaskPublicationResolutionSelection
from gridcrew_domain import ActorType
from pydantic import ValidationError


def test_legacy_fixed_recovery_and_cleanup_json_keep_original_shape() -> None:
    request = TaskRecoveryCommandRequest(
        command_id=uuid4(),
        action="resume_compensation",
        expected_projection_version=1,
        reason="Retry owned cleanup",
    )
    assert set(request.model_dump(mode="json")) == {
        "command_id",
        "action",
        "expected_projection_version",
        "reason",
    }
    result = CompensateTaskResult(
        task_id=uuid4(),
        original_operation_id=uuid4(),
        compensation_operation_id=uuid4(),
        outcome="no_delivery",
        output_artifact_id=None,
        evidence_id=None,
    )
    assert "publication_resolution" not in result.model_dump(mode="json")
    with pytest.raises(ValidationError, match="independent disposition proof"):
        CompensateTaskResult.model_validate(
            {**result.model_dump(mode="json"), "outcome": "manual_handled"}
        )


@pytest.mark.parametrize("effect", ["rolled_back", "no_effect", "retry_write", "override_budget"])
def test_human_selection_cannot_claim_an_external_reversal_or_authorize_new_IO(effect: str) -> None:
    with pytest.raises(ValidationError):
        TaskPublicationResolutionSelection.model_validate(
            {"registration_id": str(uuid4()), "frame_checksum": "a" * 64, "disposition": effect}
        )


def test_automatic_baseline_never_grants_manual_external_effect_governance() -> None:
    tenant = uuid4()
    context = ActorContext(
        uuid4(),
        ActorType.HUMAN,
        AuthenticationMethod.TRUSTED_SYSTEM,
        tenant,
        uuid4(),
        correlation_id="manual-governance",
        trace_id="a" * 32,
    )
    actions = (Action.TASK_RECOVER.value, Action.TASK_RESOLVE_PUBLICATION.value)
    grant = PolicyGrant(
        uuid4(),
        1,
        "allow",
        actions,
        {},
        1,
        policy_checksum(effect="allow", actions=actions, conditions={}),
        ScopeType.TENANT,
        automatic_baseline=True,
    )
    snapshot = AuthorizationSnapshot(context, (grant,))
    recover = AuthorizationRequest(
        Action.TASK_RECOVER.value, "task", uuid4(), ResourceScope(tenant)
    )
    resolve = AuthorizationRequest(
        Action.TASK_RESOLVE_PUBLICATION.value, "task", recover.resource_id, ResourceScope(tenant)
    )
    assert evaluate(snapshot, recover).allowed
    assert not evaluate(snapshot, resolve).allowed
