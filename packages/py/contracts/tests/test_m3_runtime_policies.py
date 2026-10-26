from __future__ import annotations

import pytest
from gridcrew_contracts.runtime_policies import (
    AutonomyPolicyDefinition,
    BudgetLimits,
    CreateRuntimePolicyVersionRequest,
    MemoryPolicyDefinition,
    ModelPolicyDefinition,
)
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError


def test_input_verification_is_versioned_without_changing_legacy_policy_bytes() -> None:
    old = ModelPolicyDefinition(name="synthetic")
    assert "input_verification" not in old.model_dump(mode="json")
    assert not old.uses_observed_usage
    assert ModelPolicyDefinition.model_validate(old.model_dump()) == old
    new = ModelPolicyDefinition(name="synthetic", input_verification="observed_usage_reference_v2")
    assert new.uses_observed_usage
    assert payload_checksum(old.model_dump(mode="json")) != payload_checksum(
        new.model_dump(mode="json")
    )
    assert new.model_dump(exclude={"input_verification"}) == old.model_dump()


@pytest.mark.parametrize("mode", [True, 1, "estimated", "", "latest"])
def test_unrecognized_verification_mode_cannot_enable_usage_based_policy(mode: object) -> None:
    with pytest.raises(ValidationError):
        ModelPolicyDefinition.model_validate({"name": "synthetic", "input_verification": mode})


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


# Golden serialized definitions captured before adding the diagnostic reverse pair.
# They contain synthetic policy metadata only; tests need no private runtime files.
LEGACY_MODEL_POLICY: dict[str, object] = {
    "schema_version": 1,
    "name": "synthetic",
    "kind": "model_policy",
    "primary_target": "bailian.cn.flash.20260715",
    "fallback_target": "ark.cn.lite.260915",
    "primary_price_version": "bailian-cn-flash-reference-20261012-v1",
    "fallback_price_version": "ark-cn-lite-standard-reference-20261012-v1",
    "egress_scope": "synthetic_non_sensitive_acceptance",
    "max_input_tokens": 8000,
    "max_output_tokens": 2000,
    "max_case_tokens": 60000,
    "max_model_calls": 6,
    "request_timeout_seconds": 60,
    "connect_timeout_seconds": 5,
    "max_repairs": 1,
    "budgets": {
        "currency": "CNY",
        "scale": 1000000,
        "total": 500000000,
        "daily": 100000000,
        "round": 30000000,
        "task": 1000000,
    },
}
QWEN37 = "bailian.cn.flash.20260715"
QWEN38 = "bailian.cn.qwen38flash.v1"
ARK_LITE = "ark.cn.lite.260915"
PRICES = {
    QWEN37: "bailian-cn-flash-reference-20261012-v1",
    QWEN38: "bailian-cn-qwen38flash-reference-20261025-v1",
    ARK_LITE: "ark-cn-lite-standard-reference-20261012-v1",
}


def policy_pair(primary: str, fallback: str) -> dict[str, object]:
    return {
        **LEGACY_MODEL_POLICY,
        "primary_target": primary,
        "fallback_target": fallback,
        "primary_price_version": PRICES[primary],
        "fallback_price_version": PRICES[fallback],
        "input_verification": "observed_usage_reference_v2",
    }


def test_default_model_policy_dump_and_checksum_remain_legacy_exact() -> None:
    actual = ModelPolicyDefinition(name="synthetic").model_dump(mode="json")
    assert actual == LEGACY_MODEL_POLICY
    assert "input_verification" not in actual
    assert payload_checksum(actual) == (
        "d0817a89d67cb851135c11bf38aa92ad869a89d2bd0bf5222fc091622c75e7cb"
    )


def test_actual_file3_policy_definition_retains_its_original_dump_and_checksum() -> None:
    original = {
        **policy_pair(QWEN38, ARK_LITE),
        "name": "M3 合成验收 Qwen3.8 Flash 主／豆包 Lite 备",  # noqa: RUF001
    }
    actual = ModelPolicyDefinition.model_validate(original).model_dump(mode="json")
    assert actual == original
    assert payload_checksum(actual) == (
        "6d28506d9785f8115c4b90ecac9adea46fd911eceaf9f1a148f0b5655b8d317a"
    )


@pytest.mark.parametrize("primary,fallback", [(QWEN37, ARK_LITE), (QWEN38, ARK_LITE)])
def test_historical_target_pairs_keep_their_actual_target_prices(
    primary: str, fallback: str
) -> None:
    original = policy_pair(primary, fallback)
    assert ModelPolicyDefinition.model_validate(original).model_dump(mode="json") == original


def test_reverse_pair_is_explicit_versioned_policy_with_original_limits() -> None:
    diagnostic = policy_pair(ARK_LITE, QWEN38)
    request = CreateRuntimePolicyVersionRequest.model_validate(
        {
            "expected_current_version": 0,
            "definition": diagnostic,
            "reason": "Separate synthetic diagnostic policy; original policy is retained",
        }
    )
    assert isinstance(request.definition, ModelPolicyDefinition)
    assert request.definition.model_dump(mode="json") == diagnostic
    assert request.definition.uses_observed_usage
    assert request.definition.budgets == BudgetLimits()
    assert request.definition.max_input_tokens == 8000
    assert request.definition.max_output_tokens == 2000
    assert request.definition.max_model_calls == 6
    assert payload_checksum(diagnostic) != payload_checksum(LEGACY_MODEL_POLICY)


@pytest.mark.parametrize(
    "primary,fallback",
    [
        (QWEN37, QWEN37),
        (QWEN38, QWEN38),
        (ARK_LITE, ARK_LITE),
        (QWEN37, QWEN38),
        (QWEN38, QWEN37),
        (ARK_LITE, QWEN37),
    ],
)
def test_reverse_support_does_not_allow_identical_same_vendor_or_legacy_reverse_targets(
    primary: str, fallback: str
) -> None:
    with pytest.raises(ValidationError, match="ordered targets"):
        ModelPolicyDefinition.model_validate(policy_pair(primary, fallback))


@pytest.mark.parametrize("primary,fallback", [(QWEN38, ARK_LITE), (ARK_LITE, QWEN38)])
@pytest.mark.parametrize("field", ["primary_price_version", "fallback_price_version"])
@pytest.mark.parametrize("wrong_price", [PRICES[QWEN37], "arbitrary-price-version"])
def test_each_policy_side_rejects_price_for_another_target_or_unknown_price(
    primary: str, fallback: str, field: str, wrong_price: str
) -> None:
    original = policy_pair(primary, fallback)
    original[field] = wrong_price
    with pytest.raises(ValidationError):
        ModelPolicyDefinition.model_validate(original)


@pytest.mark.parametrize("primary,fallback", [(QWEN38, ARK_LITE), (ARK_LITE, QWEN38)])
def test_swapping_price_roles_without_swapping_targets_is_rejected(
    primary: str, fallback: str
) -> None:
    original = policy_pair(primary, fallback)
    original["primary_price_version"] = PRICES[fallback]
    original["fallback_price_version"] = PRICES[primary]
    with pytest.raises(ValidationError, match="reference price"):
        ModelPolicyDefinition.model_validate(original)


@pytest.mark.parametrize("field", ["primary_target", "fallback_target"])
@pytest.mark.parametrize(
    "unknown_target", ["arbitrary.vendor.latest", "https://unapproved.invalid"]
)
def test_both_policy_target_roles_remain_fixed_logical_targets(
    field: str, unknown_target: str
) -> None:
    original = policy_pair(ARK_LITE, QWEN38)
    original[field] = unknown_target
    with pytest.raises(ValidationError):
        ModelPolicyDefinition.model_validate(original)


@pytest.mark.parametrize("mode", [None, "complete_chat_count_v1"])
@pytest.mark.parametrize("primary,fallback", [(QWEN38, ARK_LITE), (ARK_LITE, QWEN38)])
def test_new_primary_orders_require_observed_usage_policy(
    primary: str, fallback: str, mode: str | None
) -> None:
    original = {**policy_pair(primary, fallback), "input_verification": mode}
    with pytest.raises(ValidationError, match="observed usage"):
        ModelPolicyDefinition.model_validate(original)
