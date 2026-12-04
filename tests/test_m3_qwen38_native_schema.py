"""Qwen strict schema prevents the four actual first-response shape errors.

V12 wire hashes were captured before this change from source 9d0b8daa.
The incomplete decision is real, synthetic acceptance text; it remains invalid.
"""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from gridcrew_application.acceptance_decisions import acceptance_decision_validator
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.gateways import StructuredOutputError
from gridcrew_application.model_messages import (
    SOURCE_REQUEST_GUIDANCE,
    CompiledModelOutput,
    ModelMessageComposer,
    TrustedGovernanceProfile,
)
from gridcrew_contracts.acceptance_decisions import AcceptanceAgentDecisionV2
from gridcrew_contracts.model_repairs import STRUCTURAL_REASONS
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload
from pydantic import ValidationError

from tests import test_m3_prompt_v12_history_compatibility as history
from tests.fixtures.m3_model_sending import prepared_exchange
from tests.test_m3_native_catalog_output import definition, exact_objects
from tests.test_m3_openai_provider import target
from tests.test_m3_prompt_v10 import fixed_identities
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair

FIXTURES = Path(__file__).parent / "fixtures"
GOLDENS = json.loads((FIXTURES / "m3_qwen38_v12_wire_goldens.json").read_bytes())


@pytest.fixture
def deterministic_message_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed_identities(monkeypatch)


def bailian() -> ModelTargetDescriptor:
    return prepared_exchange()[0].target.model_copy(
        update={
            "target_key": "bailian.cn.qwen38flash.v1",
            "model": "qwen3.8-flash",
            "price_version": "bailian-cn-qwen38flash-reference-20261025-v1",
        }
    )


def compose(role: str, case: str, profile: TrustedGovernanceProfile) -> tuple[Any, Any, bytes]:
    fixture, approved = bound_fixture(role, version=22, case_id=f"{role}-{case}")
    m = fixture.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile=profile,
    )
    return fixture, approved, raw


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("case", ["N02", "S05", "S09"])
@pytest.mark.parametrize("repaired", [False, True])
def test_qwen_v13_uses_exact_compiled_schema_and_keeps_original_inputs(
    role: str, case: str, repaired: bool
) -> None:
    fixture, approved, raw = compose(role, case, "gridcrew.model.trusted-governance.v13")
    m = fixture.m
    wire_raw = repair(raw) if repaired else raw
    body = json.loads(_encode_text_chat_payload(m.request, bailian(), wire_raw))
    openai = json.loads(_encode_text_chat_payload(m.request, target(), wire_raw))
    assert body["response_format"] == openai["response_format"]
    assert body["messages"] == openai["messages"]
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["enable_thinking"] is False
    boundary = observe_input_boundary(
        m.request,
        wire_raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    )
    assert not boundary.violations
    schema = body["response_format"]["json_schema"]["schema"]
    assert "uncertainty" in schema["required"]
    uncertainty = schema["properties"]["uncertainty"]
    if "$ref" in uncertainty:
        uncertainty = definition(schema, uncertainty)
    assert uncertainty["type"] == "string"
    assert exact_objects(schema, schema["properties"]["position_reference"]) == [
        m.release.content.position.model_dump(mode="json")
    ]
    plan = definition(schema, schema["properties"]["plan"]["items"])
    capability = definition(schema, plan["properties"]["capability"])
    selected = definition(schema, schema["properties"]["selected_skill"]["anyOf"][0])
    assert "scope" in capability["required"] and "scope" in selected["required"]
    assert "agent.argument_sources_conflict" not in STRUCTURAL_REASONS
    assert len(STRUCTURAL_REASONS) == 6


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("repaired", [False, True])
@pytest.mark.parametrize("provider", ["openai", "bailian", "ark"])
@pytest.mark.usefixtures("deterministic_message_identity")
def test_v12_complete_wire_bytes_remain_exact(role: str, repaired: bool, provider: str) -> None:
    fixture, _, raw = compose(role, "N02", "gridcrew.model.trusted-governance.v12")
    selected = {
        "openai": target(),
        "bailian": bailian(),
        "ark": prepared_exchange(primary=False)[0].target,
    }[provider]
    wire = _encode_text_chat_payload(fixture.m.request, selected, repair(raw) if repaired else raw)
    assert [len(wire), hashlib.sha256(wire).hexdigest()] == GOLDENS[f"{role}/{repaired}/{provider}"]


def test_real_incomplete_response_remains_rejected_without_rewriting_it() -> None:
    raw = (FIXTURES / "m3_qwen38_incomplete_decision.json").read_bytes()
    with pytest.raises(StructuredOutputError) as caught:
        acceptance_decision_validator().validate(raw)
    assert caught.value.reason_code == "schema_validation"
    with pytest.raises(ValidationError) as details:
        AcceptanceAgentDecisionV2.model_validate_json(raw, strict=True)
    assert {(item["loc"], item["type"]) for item in details.value.errors()} == {
        (("position_reference", "scope"), "missing"),
        (("selected_skill", "scope"), "missing"),
        (("plan", 0, "capability", "scope"), "missing"),
        (("uncertainty",), "string_type"),
    }


def test_v13_changes_only_governance_marker_before_provider_encoding() -> None:
    fixture, approved, old = compose("file_verify", "N02", "gridcrew.model.trusted-governance.v12")
    m = fixture.m
    new = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile="gridcrew.model.trusted-governance.v13",
    )
    before, after = json.loads(old), json.loads(new)
    system = json.loads(before[0]["content"])
    system["governance"]["profile"] = "gridcrew.model.trusted-governance.v13"
    assert system == json.loads(after[0]["content"])
    assert before[1:] == after[1:]
    # Other Bailian targets do not silently opt into this new wire protocol.
    fixture, _, raw = compose("file_verify", "N02", "gridcrew.model.trusted-governance.v13")
    legacy = json.loads(
        _encode_text_chat_payload(fixture.m.request, prepared_exchange()[0].target, raw)
    )
    assert legacy["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("repaired", [False, True])
@pytest.mark.parametrize(
    "profile", ["gridcrew.model.trusted-governance.v13", "gridcrew.model.trusted-governance.v14"]
)
async def test_new_history_reconstructs_original_and_repair_without_authority_or_writes(
    monkeypatch: pytest.MonkeyPatch, repaired: bool, profile: TrustedGovernanceProfile
) -> None:
    original = history.history_fixture

    def fixture() -> tuple[Any, Any]:
        f, approved = original()
        output = f.m.validator
        f.m.composer = ModelMessageComposer(
            (CompiledModelOutput(output.contract, output.schema_bytes),),
            agent_capabilities=f.contracts,
            compact_schema_annotations=True,
            governance_profile=profile,
        )
        return f, approved

    monkeypatch.setattr(history, "history_fixture", fixture)
    await history.test_v12_bound_history_and_input_observer_reconstruct_without_execution(
        monkeypatch, repaired
    )


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("case", ["N02", "S05", "S09"])
def test_source_index_explanation_does_not_add_inputs_or_answers(role: str, case: str) -> None:
    fixture, approved, previous = compose(role, case, "gridcrew.model.trusted-governance.v13")
    m = fixture.m
    current = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile="gridcrew.model.trusted-governance.v14",
    )
    old, new = json.loads(previous), json.loads(current)
    assert old[1:] == new[1:]
    before, after = json.loads(old[0]["content"]), json.loads(new[0]["content"])
    governance = before["governance"]
    governance["profile"] = "gridcrew.model.trusted-governance.v14"
    governance["instructions"] += SOURCE_REQUEST_GUIDANCE
    assert before == after
    wire_before = json.loads(_encode_text_chat_payload(m.request, bailian(), previous))
    wire_after = json.loads(_encode_text_chat_payload(m.request, bailian(), current))
    assert wire_before["response_format"] == wire_after["response_format"]
    assert wire_before["messages"][1:] == wire_after["messages"][1:]
    assert not observe_input_boundary(
        m.request,
        current,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    ).violations
