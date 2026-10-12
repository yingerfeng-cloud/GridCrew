from __future__ import annotations

import pytest
from gridcrew_contracts.runtime_policies import (
    AutonomyPolicyDefinition,
    BudgetLimits,
    CreateRuntimePolicyVersionRequest,
    MemoryPolicyDefinition,
    ModelPolicyDefinition,
)
from pydantic import ValidationError


@pytest.mark.parametrize(
    "field,value",
    [
        ("total", 500000001),
        ("daily", 100000001),
        ("round", 30000001),
        ("task", 1000001),
        ("task", True),
        ("task", 1.1),
        ("currency", "USD"),
        ("scale", 100),
    ],
)
def test_budget_cannot_widen_authorized_caps(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        BudgetLimits.model_validate({field: value})


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_input_tokens", 8001),
        ("max_output_tokens", 2001),
        ("max_case_tokens", 60001),
        ("max_model_calls", 7),
        ("request_timeout_seconds", 61),
        ("connect_timeout_seconds", 6),
        ("max_repairs", 2),
        ("primary_target", "arbitrary.vendor.latest"),
        ("endpoint", "https://unapproved.invalid"),
        ("api_key", "test-placeholder"),
        ("account_verified", True),
        ("calls_enabled", True),
    ],
)
def test_model_policy_rejects_unapproved_limits_and_client_claims(
    field: str, value: object
) -> None:
    with pytest.raises(ValidationError):
        ModelPolicyDefinition.model_validate({"name": "synthetic", field: value})


def test_runtime_policy_cannot_enable_long_term_write_or_automatic_high_risk() -> None:
    with pytest.raises(ValidationError):
        MemoryPolicyDefinition.model_validate({"name": "memory", "long_term_write": True})
    for changes in (
        {"maximum_level": "L4"},
        {"high_risk_requires_approval": False},
        {"max_steps": 9},
        {"max_tool_operations": 5},
    ):
        with pytest.raises(ValidationError):
            AutonomyPolicyDefinition.model_validate({"name": "autonomy", **changes})
    with pytest.raises(ValidationError):
        BudgetLimits(total=1, daily=100)


@pytest.mark.parametrize("claim", ["tenant_id", "published", "authorization_allowed", "passed"])
def test_version_request_is_not_an_authority_assertion(claim: str) -> None:
    with pytest.raises(ValidationError):
        CreateRuntimePolicyVersionRequest.model_validate(
            {
                "expected_current_version": 0,
                "definition": {"kind": "memory_policy", "name": "memory"},
                "reason": "synthetic",
                claim: True,
            }
        )


@pytest.mark.parametrize(
    "document",
    [
        {"kind": "model_policy", "name": "strict", "schema_version": True},
        {
            "kind": "model_policy",
            "name": "strict",
            "request_timeout_seconds": 1,
            "connect_timeout_seconds": 5,
        },
        {"kind": "autonomy_policy", "name": "strict", "high_risk_requires_approval": 1},
        {"kind": "memory_policy", "name": "strict", "long_term_write": 0},
    ],
)
def test_policy_flags_and_deadlines_are_unambiguous(document: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CreateRuntimePolicyVersionRequest.model_validate(
            {"expected_current_version": 0, "definition": document, "reason": "strict guard"}
        )
