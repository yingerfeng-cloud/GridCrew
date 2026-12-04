from __future__ import annotations

from uuid import uuid4

import pytest
from gridcrew_contracts.registry import (
    CreateRegistryObjectRequest,
    RegistryGovernance,
    UpdateRegistryObjectRequest,
)
from pydantic import ValidationError


@pytest.mark.parametrize(
    "injected", ["tenant_id", "authorization_allowed", "executable", "api_key", "current_version"]
)
def test_creation_does_not_accept_identity_permission_or_credential_flags(injected: str) -> None:
    with pytest.raises(ValidationError):
        CreateRegistryObjectRequest.model_validate(
            {
                "business_key": "safe-capability",
                "name": "safe",
                "owner_principal_id": str(uuid4()),
                "reason": "test",
                injected: "test-placeholder",
            }
        )


def test_workspace_requires_real_organization_shape_and_update_cannot_retarget() -> None:
    with pytest.raises(ValidationError, match="workspace requires"):
        CreateRegistryObjectRequest(
            business_key="safe",
            name="safe",
            owner_principal_id=uuid4(),
            workspace_id=uuid4(),
            reason="test",
        )
    with pytest.raises(ValidationError):
        UpdateRegistryObjectRequest.model_validate(
            {"organization_id": str(uuid4()), "name": "retarget", "reason": "test"}
        )
    with pytest.raises(ValidationError):
        UpdateRegistryObjectRequest(reason="empty")


@pytest.mark.parametrize(
    "governance",
    [
        {"summary": "wrong", "maximum_autonomy": "L4"},
        {"summary": "wrong", "timeout_seconds": True},
        {"summary": " padded "},
        {"summary": "wrong", "required_actions": ["skill:read", "skill:read"]},
    ],
)
def test_governance_is_bounded_and_does_not_allow_automation_or_duplicates(
    governance: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        RegistryGovernance.model_validate(governance)
