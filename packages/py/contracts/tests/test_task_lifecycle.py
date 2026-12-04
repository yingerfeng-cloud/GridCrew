"""Lifecycle requests cannot carry execution authority or arbitrary recovery."""

from uuid import uuid4

import pytest
from gridcrew_contracts import RequestTaskCancelRequest, TaskRecoveryCommandRequest
from pydantic import ValidationError


@pytest.mark.parametrize("version", [True, "1", 1.5, 0, -1])
@pytest.mark.parametrize("recovery", [False, True])
def test_lifecycle_requires_a_positive_exact_projection_integer(
    version: object, recovery: bool
) -> None:
    body = {"command_id": uuid4(), "expected_projection_version": version, "reason": "verify"}
    model = TaskRecoveryCommandRequest if recovery else RequestTaskCancelRequest
    if recovery:
        body["action"] = "resume_compensation"
    with pytest.raises(ValidationError):
        model.model_validate(body)


@pytest.mark.parametrize(
    "field", ["actor_id", "run_id", "tenant_id", "status", "script", "task_queue"]
)
def test_cancel_rejects_client_execution_authority(field: str) -> None:
    with pytest.raises(ValidationError):
        RequestTaskCancelRequest.model_validate(
            {
                "command_id": uuid4(),
                "expected_projection_version": 1,
                "reason": "verify",
                field: "untrusted",
            }
        )


@pytest.mark.parametrize(
    "action", ["mark_completed", "reassign", "confirm_receipt", "retry_allowed_step"]
)
def test_unimplemented_or_arbitrary_recovery_is_rejected(action: str) -> None:
    with pytest.raises(ValidationError):
        TaskRecoveryCommandRequest.model_validate(
            {
                "command_id": uuid4(),
                "expected_projection_version": 1,
                "reason": "verify",
                "action": action,
            }
        )
