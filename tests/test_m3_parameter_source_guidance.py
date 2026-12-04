"""Versioned model guidance preserves the existing parameter and semantic authority."""

import json

import pytest
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.model_messages import (
    PARAMETER_SOURCE_GUIDANCE,
    trusted_governance_context,
)
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_repairs import STRUCTURAL_REASONS
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload

from tests.fixtures.m3_model_sending import prepared_exchange
from tests.test_m3_openai_provider import target
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("case", ["N02", "S05", "S09"])
@pytest.mark.parametrize("repaired", [False, True])
def test_guidance_survives_both_native_encoders_and_independent_input_recheck(
    role: str, case: str, repaired: bool
) -> None:
    fixture, approved = bound_fixture(role, version=22, case_id=f"{role}-{case}")
    m = fixture.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile="gridcrew.model.trusted-governance.v12",
    )
    inputs = ModelCallInputs.model_validate(
        m.request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
    )
    assert (
        m.composer.compose(
            inputs,
            m.release,
            m.prompt,
            m.sources,
            approved_case_input=approved,
            autonomy_policy=fixture.policy,
            governance_profile="gridcrew.model.trusted-governance.v12",
        )
        == raw
    )
    old = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile="gridcrew.model.trusted-governance.v11",
    )
    current_rows, old_rows = json.loads(raw), json.loads(old)
    current_system = json.loads(current_rows[0]["content"])
    old_system = json.loads(old_rows[0]["content"])
    current = current_system.pop("governance")
    previous = old_system.pop("governance")
    assert current_system == old_system and current_rows[1] == old_rows[1]
    assert current == {
        **previous,
        "profile": "gridcrew.model.trusted-governance.v12",
        "instructions": previous["instructions"] + PARAMETER_SOURCE_GUIDANCE,
    }
    raw = repair(raw) if repaired else raw
    assert approved.case_id is not None
    boundary = observe_input_boundary(
        m.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    )
    assert not boundary.violations and boundary.messages_checksum
    for provider in (prepared_exchange(primary=False)[0].target, target()):
        wire = json.loads(_encode_text_chat_payload(m.request, provider, raw))
        assert wire["response_format"]["json_schema"]["strict"] is True
        assert PARAMETER_SOURCE_GUIDANCE.strip() in wire["messages"][0]["content"]


def test_v12_preserves_policy_and_keeps_semantic_conflicts_nonrepairable() -> None:
    fixture, _ = bound_fixture(version=22)
    previous = trusted_governance_context(
        fixture.m.release, fixture.policy, profile="gridcrew.model.trusted-governance.v11"
    )
    current = trusted_governance_context(
        fixture.m.release, fixture.policy, profile="gridcrew.model.trusted-governance.v12"
    )
    assert current["limits"] == previous["limits"]
    assert current["policy_checksum"] == previous["policy_checksum"]
    assert "agent.argument_sources_conflict" not in STRUCTURAL_REASONS
    assert len(STRUCTURAL_REASONS) == 6
