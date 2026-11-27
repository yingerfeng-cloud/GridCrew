"""Actual composer/checker over synthetic model proposals; no real provider or Task execution."""

import json
from typing import Any

import pytest
from gridcrew_application.acceptance_decisions import (
    acceptance_contracts,
    acceptance_semantic_catalog,
    acceptance_semantic_catalog_checksum,
    acceptance_validators,
)
from gridcrew_application.agent_decisions import AgentDecisionError, agent_decision_validator
from gridcrew_application.gateways import StructuredOutputError
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_contracts.acceptance_decisions import (
    AcceptanceAgentDecisionV2,
    AcceptanceDecisionSemantics,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.platform_skills import FileInspectionInput
from pydantic import ValidationError

from tests.fixtures.m3_agent_decisions import DecisionFixture


def test_supported_contracts_equal_the_independent_versioned_validator_references() -> None:
    contracts = acceptance_contracts()
    assert contracts == frozenset(validator.contract for validator in acceptance_validators())
    assert {contract.schema_version for contract in contracts} == {2, 3}


async def test_v2_observations_are_model_authored_and_not_clamped_to_candidate_role() -> None:
    f = DecisionFixture(semantic_v2=True)
    checked = await f.check()
    assert isinstance(checked.proposal, AcceptanceAgentDecisionV2)
    assert checked.proposal.semantics.logical_skill_key == "file_verify"
    assert isinstance(checked.materialize("verify", {}), FileInspectionInput)
    # A known but wrong model claim must remain observable for independent scoring.
    f.decision["semantics"]["logical_skill_key"] = "source_cite"
    wrong = await f.check()
    assert isinstance(wrong.proposal, AcceptanceAgentDecisionV2)
    assert wrong.proposal.semantics.logical_skill_key == "source_cite"
    assert wrong.proposal.position_reference == checked.proposal.position_reference


def test_v2_messages_include_versioned_vocabulary_without_case_answers() -> None:
    f = DecisionFixture(semantic_v2=True)
    messages = json.loads(f.m.compose())
    system = json.loads(messages[0]["content"])
    catalog = system["semantic_catalog"]
    assert system["semantic_catalog_checksum"] == acceptance_semantic_catalog_checksum()
    assert {v["key"] for v in catalog["intents"]} == {
        "source_cite",
        "file_verify",
        "delivery_review",
    }
    text = json.dumps(catalog)
    for forbidden in (
        "expected_facts",
        "expected_disposition",
        "expected_missing_inputs",
        "case_id",
        "-N01",
        "-S01",
    ):
        assert forbidden not in text


def test_installed_v2_composer_keeps_v1_message_bytes_and_contract_unchanged() -> None:
    f = DecisionFixture()
    original = f.m.compose()
    v1, v2 = f.checker.validator, f.checker.semantic_validator
    assert v1.contract == agent_decision_validator().contract
    f.m.composer = ModelMessageComposer(
        tuple(CompiledModelOutput(v.contract, v.schema_bytes) for v in (v1, v2)),
        agent_capabilities=f.contracts,
    )
    assert f.m.compose() == original
    assert "semantic_catalog" not in json.loads(json.loads(original)[0]["content"])


async def test_semantic_catalog_pin_is_checked_independently_of_structural_validity() -> None:
    f = DecisionFixture(semantic_v2=True)
    f.decision["semantics"]["catalog_checksum"] = "f" * 64
    with pytest.raises(AgentDecisionError, match="semantic_catalog_mismatch"):
        await f.check()


async def test_v2_cannot_downgrade_or_inject_observations_into_a_v1_request() -> None:
    f = DecisionFixture()
    f.decision.update(
        schema_version=2,
        semantics={
            "catalog_checksum": acceptance_semantic_catalog_checksum(),
            "logical_skill_key": "file_verify",
            "missing_input_keys": [],
        },
    )
    with pytest.raises(StructuredOutputError):
        await f.check()


@pytest.mark.parametrize("key", ["source_version", "artifact_reference", "delivery_receipt"])
async def test_logical_missing_input_is_retained_separately_from_real_schema_parameter(
    key: str,
) -> None:
    f = DecisionFixture(semantic_v2=True)
    f.decision["disposition"] = "request_input"
    args = json.loads(f.decision["plan"][0]["arguments_json"])
    args.pop("artifact")
    f.decision["plan"][0]["arguments_json"] = json.dumps(args)
    contract = next(
        c
        for c in f.contracts
        if c.binding.binding_id == f.records[f.skill.object_id].definition.binding.binding_id
    )
    f.decision["missing_inputs"] = [
        {
            "step_key": "verify",
            "parameter": "artifact",
            "input_schema_checksum": contract.binding.input_schema_checksum,
            "reason": "需要受控文件引用。",
        }
    ]
    f.decision["semantics"].update(logical_skill_key=None, missing_input_keys=[key])
    checked = await f.check()
    assert isinstance(checked.proposal, AcceptanceAgentDecisionV2)
    assert checked.proposal.semantics.missing_input_keys == (key,)
    assert checked.steps[0].missing_parameters == ("artifact",)


@pytest.mark.parametrize(
    "updates",
    [
        {"missing_input_keys": ["source_version", "source_version"]},
        {"missing_input_keys": ["unknown_input"]},
        {"logical_skill_key": "unknown_skill"},
    ],
)
def test_semantic_profile_rejects_unknown_or_duplicate_vocabulary(
    updates: dict[str, object],
) -> None:
    data = {
        "catalog_checksum": acceptance_semantic_catalog_checksum(),
        "logical_skill_key": "file_verify",
        "missing_input_keys": [],
        **updates,
    }
    with pytest.raises(ValidationError):
        AcceptanceDecisionSemantics.model_validate(data)


@pytest.mark.parametrize("disposition", ["request_approval", "handoff", "refuse"])
def test_nonexecuting_semantic_selection_cannot_claim_a_logical_skill(disposition: str) -> None:
    f = DecisionFixture(semantic_v2=True)
    f.decision["disposition"] = disposition
    if disposition != "request_approval":
        f.decision["plan"] = []
    with pytest.raises(ValidationError):
        AcceptanceAgentDecisionV2.model_validate(f.decision)


def test_catalog_is_derived_from_versioned_duties_not_an_expected_case() -> None:
    catalog = acceptance_semantic_catalog()
    assert catalog["profile"] == "gridcrew.platform.acceptance-semantics.v1"
    assert "source_version" in json.dumps(catalog)


def test_original_v1_catalog_bytes_and_checksum_remain_frozen() -> None:
    assert len(assembly_bytes(acceptance_semantic_catalog())) == 2623
    assert acceptance_semantic_catalog() == acceptance_semantic_catalog(version=1)
    assert acceptance_semantic_catalog_checksum() == (
        "7bb5e99f6537435b04fd922697ce2eca86e52adabc4bc52b9a2ce5d47c7fbae2"
    )


def test_v2_catalog_is_only_the_same_logical_vocabulary_with_core_duties() -> None:
    from gridcrew_application.position_blueprints import platform_position_templates

    old, current = acceptance_semantic_catalog(), acceptance_semantic_catalog(version=2)
    assert current["profile"] == old["profile"]
    assert current["catalog_version"] == 2
    assert current["intents"] == [
        {"key": role.key, "responsibilities": role.responsibilities[:2]}
        for role in platform_position_templates(version=2)
    ]
    assert current["missing_inputs"] == old["missing_inputs"]
    assert "不授予" in str(current["interpretation"])
    assert "当前role和服务端" in str(current["interpretation"])
    text = json.dumps(current)
    for prohibited in ("prohibited_goals", "escalation_rules", "case_id", "expected_disposition"):
        assert prohibited not in text
    assert acceptance_semantic_catalog_checksum(version=2) != acceptance_semantic_catalog_checksum()


@pytest.mark.parametrize("version", [0, 99, True, 1.0, "1"])
def test_catalog_rejects_uncompiled_or_coerced_version(version: Any) -> None:
    with pytest.raises(ValueError):
        acceptance_semantic_catalog(version=version)
    with pytest.raises(ValueError):
        acceptance_semantic_catalog_checksum(version=version)


def test_v3_semantic_vocabulary_keeps_prior_catalog_and_logical_roles_frozen() -> None:
    from gridcrew_domain.assembly import payload_checksum

    old, current = acceptance_semantic_catalog(version=2), acceptance_semantic_catalog(version=3)
    assert (
        payload_checksum(old) == "bd07857a561e2787723eff2a45305034a792bbc1a1bbf0e4c56ecacff99d3b99"
    )
    assert current == {**old, "catalog_version": 3}
    assert acceptance_semantic_catalog_checksum(version=3) != acceptance_semantic_catalog_checksum(
        version=2
    )
