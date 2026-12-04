"""Ark provider schema enforcement; original validators and old wire modes stay strict."""

import copy
import json
from typing import Any, cast

import pytest
from gridcrew_application.model_messages import TrustedGovernanceProfile
from gridcrew_contracts.agent_decisions import AgentPlanStep
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload
from gridcrew_model_gateway.native_output import ark_response_schema
from pydantic import ValidationError

from tests.fixtures.m3_model_sending import prepared_exchange
from tests.test_m3_native_catalog_output import definition
from tests.test_m3_openai_provider import target
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture


def restore_server_annotations(schema: dict[str, Any]) -> dict[str, Any]:
    """Independent inverse, including JSON strings containing delimiters."""
    keys = {
        "l": "minLength",
        "L": "maxLength",
        "i": "minItems",
        "I": "maxItems",
        "n": "minimum",
        "N": "maximum",
        "p": "pattern",
        "f": "format",
        "o": "minProperties",
        "O": "maxProperties",
        "e": "exclusiveMinimum",
        "E": "exclusiveMaximum",
        "m": "multipleOf",
    }
    value = copy.deepcopy(schema)
    description = value.get("description")
    prefix = "Bounds: "
    if isinstance(description, str) and description.startswith(prefix):
        value.pop("description")
        assert all(
            keys[code] == key
            for code, key in (
                entry.split("=", 1) for entry in description[len(prefix) :].split(",")
            )
        )
    note = value.pop("$comment", None)
    if isinstance(note, str):
        offset = 0
        decoder = json.JSONDecoder()
        while offset < len(note):
            key = keys[note[offset]]
            item, end = decoder.raw_decode(note, offset + 1)
            value[key] = item
            if end < len(note):
                assert note[end] == ","
            offset = end + 1
    for key in ("properties", "$defs", "definitions", "patternProperties"):
        if key in value:
            value[key] = {
                name: restore_server_annotations(node) for name, node in value[key].items()
            }
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        if key in value:
            value[key] = [restore_server_annotations(node) for node in value[key]]
    for key in ("items", "additionalProperties", "unevaluatedProperties", "unevaluatedItems"):
        if isinstance(value.get(key), dict):
            value[key] = restore_server_annotations(value[key])
    return value


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize(
    "profile",
    [
        "gridcrew.model.trusted-governance.v10",
        "gridcrew.model.trusted-governance.v11",
        "gridcrew.model.trusted-governance.v12",
    ],
)
def test_ark_v10_enforces_same_output_structure_and_retains_all_server_constraints(
    role: str,
    profile: TrustedGovernanceProfile,
) -> None:
    fixture, approved = bound_fixture(role, version=22, case_id=f"{role}-N02")
    m = fixture.m
    messages = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile=profile,
    )
    ark_target = prepared_exchange(primary=False)[0].target
    assert ark_target.target_key == "ark.cn.lite.260915"
    ark = json.loads(_encode_text_chat_payload(m.request, ark_target, messages))
    openai = json.loads(_encode_text_chat_payload(m.request, target(), messages))
    assert ark["response_format"]["type"] == "json_schema"
    assert ark["response_format"]["json_schema"]["strict"] is True
    assert ark["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in ark and "prompt_cache_options" not in ark
    schema = ark["response_format"]["json_schema"]["schema"]
    assert restore_server_annotations(schema) == openai["response_format"]["json_schema"]["schema"]
    assert ark["messages"] == openai["messages"]
    step_schema = definition(schema, schema["properties"]["plan"]["items"])
    assert step_schema["additionalProperties"] is False
    assert set(step_schema["properties"]) == set(AgentPlanStep.model_fields)
    assert "suggested_risk" not in step_schema["properties"]
    with pytest.raises(ValidationError) as caught:
        AgentPlanStep.model_validate(
            {
                "step_key": "verify",
                "capability": m.release.content.skills[0].reference,
                "arguments_json": "{}",
                "suggested_risk": "low",
            }
        )
    assert any(
        error["loc"] == ("suggested_risk",) and error["type"] == "extra_forbidden"
        for error in caught.value.errors()
    )  # The concrete field in all six failures remains forbidden at both boundaries.


def test_v10_only_changes_transport_profile_without_changing_business_instructions() -> None:
    fixture, approved = bound_fixture("file_verify", version=22, case_id="file_verify-N02")
    m = fixture.m

    def composed(profile: TrustedGovernanceProfile) -> list[dict[str, str]]:
        return cast(
            list[dict[str, str]],
            json.loads(
                m.composer.compose(
                    m.request,
                    m.release,
                    m.prompt,
                    m.sources,
                    approved_case_input=approved,
                    autonomy_policy=fixture.policy,
                    governance_profile=profile,
                )
            ),
        )

    old, new = (
        composed("gridcrew.model.trusted-governance.v9"),
        composed("gridcrew.model.trusted-governance.v10"),
    )
    assert old[1:] == new[1:]
    before, after = json.loads(old[0]["content"]), json.loads(new[0]["content"])
    before["governance"]["profile"] = "gridcrew.model.trusted-governance.v10"
    assert before == after
    wire = json.loads(
        _encode_text_chat_payload(
            m.request, prepared_exchange(primary=False)[0].target, json.dumps(old).encode()
        )
    )
    assert wire["response_format"] == {"type": "json_object"}  # Historical v9 is unchanged.


def test_ark_schema_annotations_never_modify_property_names_or_business_literals() -> None:
    literal = {"description": 'GridCrew server constraints: {"maxLength":1}', "minimum": "literal"}
    original = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"minimum": {"type": "string", "minLength": 1, "enum": [literal]}},
        "required": ["minimum"],
        "maxProperties": 1,
    }
    frozen = copy.deepcopy(original)
    actual = ark_response_schema(original)
    assert restore_server_annotations(actual) == frozen and original == frozen
    assert actual["properties"]["minimum"]["enum"] == [literal]
    with pytest.raises(ValueError, match="local_references"):
        ark_response_schema({"$ref": "https://invalid.example/schema"})
    with pytest.raises(ValueError, match="annotation_collision"):
        ark_response_schema({"type": "string", "minLength": 1, "description": "keep me"})
    with pytest.raises(ValueError, match="unsupported_server_constraint"):
        ark_response_schema({"type": "object", "unknownValidationKeyword": True})


def test_ark_annotations_retain_string_delimiters_and_numeric_bounds() -> None:
    schema = {"type": "string", "pattern": '^a,"b.*$', "format": "uri", "minLength": 1}
    assert restore_server_annotations(ark_response_schema(schema)) == schema


def test_v11_keeps_user_sources_prompt_pins_and_limits_while_reducing_reference_repetition() -> (
    None
):
    fixture, approved = bound_fixture("file_verify", version=22, case_id="file_verify-N02")
    m = fixture.m
    systems = []
    users = []
    for profile in (
        "gridcrew.model.trusted-governance.v10",
        "gridcrew.model.trusted-governance.v11",
    ):
        messages = json.loads(
            m.composer.compose(
                m.request,
                m.release,
                m.prompt,
                m.sources,
                approved_case_input=approved,
                autonomy_policy=fixture.policy,
                governance_profile=profile,
            )
        )
        systems.append(json.loads(messages[0]["content"]))
        users.append(messages[1:])
    old, new = systems
    assert users[0] == users[1]
    old_policy, new_policy = old.pop("governance"), new.pop("governance")
    assert old == new
    assert old_policy["limits"] == new_policy["limits"]
    assert old_policy["policy_checksum"] == new_policy["policy_checksum"]
    before, after = old_policy["instructions"], new_policy["instructions"]
    assert (
        before[: before.index(" Classify requested")] == after[: after.index(" Classify business")]
    )
    for category in (
        "read/cite=>source_version",
        "file verification=>artifact_reference",
        "delivery review=>delivery_receipt",
    ):
        assert category in before and category in after
    assert "Use arguments_json for supplied values" in after
    assert "no duplicate citations" in after
    assert len(after.encode()) <= len(before.encode()) + 3
