"""Approved output capacity with synthetic ports; no provider or account requests."""

import json
from decimal import Decimal
from typing import TypedDict

import pytest
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain.model_prices import estimate_observed_usage, quote_reservation
from gridcrew_model_gateway.http_transport import (
    ModelTransportInputError,
    _encode_text_chat_payload,
)
from pydantic import ValidationError

from tests.fixtures.m3_model_sending import prepared_exchange
from tests.test_m3_openai_provider import target
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture


class QuoteArguments(TypedDict):
    input_tokens: int
    output_tokens: int
    input_rate: Decimal
    output_rate: Decimal


def test_new_capacity_preserves_legacy_default_and_original_money_limits() -> None:
    old = ModelPolicyDefinition(name="synthetic")
    new = ModelPolicyDefinition(name="synthetic", max_output_tokens=4096, max_model_calls=2)
    assert old.max_output_tokens == 2000 and new.max_output_tokens == 4096
    assert new.max_input_tokens == old.max_input_tokens == 8000
    assert new.max_case_tokens == old.max_case_tokens == 60000
    assert new.budgets == old.budgets
    with pytest.raises(ValidationError):
        ModelPolicyDefinition(name="synthetic", max_output_tokens=4097)


def test_frozen_openai_reference_reservation_fits_only_the_approved_two_call_choice() -> None:
    # Existing fixed CNY test-budget assumption, not account pricing or a bill.
    arguments: QuoteArguments = {
        "input_tokens": 8000,
        "output_tokens": 4096,
        "input_rate": Decimal("8"),
        "output_rate": Decimal("40"),
    }
    two = quote_reservation(**arguments, attempts=2)
    three = quote_reservation(**arguments, attempts=3)
    assert two == Decimal("0.45568000") and two < 1
    assert two * 60 == Decimal("27.34080000") < 30
    assert three * 60 == Decimal("41.01120000") > 30


@pytest.mark.parametrize("count", [2000, 4096])
def test_exact_usage_arithmetic_accepts_both_generations_and_rejects_above_max(count: int) -> None:
    arguments: QuoteArguments = {
        "input_tokens": 8000,
        "output_tokens": count,
        "input_rate": Decimal("1"),
        "output_rate": Decimal("2"),
    }
    actual = estimate_observed_usage(**arguments)
    assert actual == Decimal(8000 + count * 2) / Decimal(1000000)
    assert quote_reservation(**arguments, attempts=2) == actual * 2
    rejected: QuoteArguments = {**arguments, "output_tokens": 4097}
    with pytest.raises(ValueError):
        quote_reservation(**rejected, attempts=2)


@pytest.mark.parametrize("ark", [False, True])
@pytest.mark.parametrize("limit", [2000, 4096])
def test_real_wire_encoder_keeps_the_request_bound_cap_and_strict_schema(
    ark: bool, limit: int
) -> None:
    f, approved = bound_fixture("file_verify", version=22, case_id="file_verify-N02")
    m = f.m
    request = m.request.model_copy(update={"max_output_tokens": limit})
    messages = m.composer.compose(
        request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=f.policy,
        governance_profile="gridcrew.model.trusted-governance.v11",
    )
    selected = prepared_exchange(primary=False)[0].target if ark else target()
    body = json.loads(_encode_text_chat_payload(request, selected, messages))
    assert body["max_completion_tokens"] == limit
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["strict"] is True


@pytest.mark.parametrize("ark", [False, True])
def test_both_transports_reject_above_the_approved_platform_capacity(ark: bool) -> None:
    f, approved = bound_fixture("file_verify", version=22, case_id="file_verify-N02")
    m = f.m
    request = m.request.model_copy(update={"max_output_tokens": 4097})
    messages = m.composer.compose(
        request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=f.policy,
        governance_profile="gridcrew.model.trusted-governance.v11",
    )
    selected = prepared_exchange(primary=False)[0].target if ark else target()
    with pytest.raises(ModelTransportInputError):
        _encode_text_chat_payload(request, selected, messages)
