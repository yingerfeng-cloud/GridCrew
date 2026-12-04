from uuid import uuid4

import pytest
from gridcrew_contracts.employee_assembly import (
    CreateAssemblyCandidateRequest,
    CreateAssemblyDraftRequest,
    UpdateAssemblyDraftRequest,
)
from pydantic import ValidationError


@pytest.mark.parametrize(
    "claim",
    [
        "tenant_id",
        "employee_id",
        "owner_principal_id",
        "revision",
        "published",
        "passed",
        "authorization_allowed",
        "evaluation_principal_id",
    ],
)
def test_draft_request_does_not_accept_identity_or_lifecycle_claims(claim: str) -> None:
    with pytest.raises(ValidationError):
        CreateAssemblyDraftRequest.model_validate({"reason": "strict", claim: str(uuid4())})


@pytest.mark.parametrize("claim", ["passed", "formal", "workspace_id", "budget_approved"])
def test_candidate_request_cannot_claim_execution_qualification(claim: str) -> None:
    with pytest.raises(ValidationError):
        CreateAssemblyCandidateRequest.model_validate({"reason": "strict", claim: True})


def test_partial_draft_is_explicit_and_update_requires_real_content() -> None:
    assert CreateAssemblyDraftRequest(reason="save later").content is None
    with pytest.raises(ValidationError):
        UpdateAssemblyDraftRequest.model_validate({"reason": "missing body"})
