"""Constrained generation prevents malformed quoted arguments; validation stays strict."""

import copy
import json
import re
from typing import Any, cast

import pytest
from gridcrew_application.model_messages import (
    CompiledModelOutput,
    ModelMessageComposer,
    TrustedGovernanceProfile,
)
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload
from gridcrew_model_gateway.native_arguments import (
    JSON_ARGUMENT_LEXEMES,
    compact_single_use_definitions,
)
from gridcrew_model_gateway.native_catalog import _definition

from tests.test_m3_governance_v19_input_capacity import TARGETS
from tests.test_m3_governance_v25_wire_metadata import expand
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair
from tests.test_m3_prompt_v15_history_compatibility import history_fixture
from tests.test_m3_prompt_v15_history_compatibility import (
    test_current_and_historical_observation_prompt_rebuild_is_read_only as check_history,
)


@pytest.mark.parametrize("escaped", [False, True])
@pytest.mark.parametrize(
    "value",
    [
        {},
        {"document": {"key": "doc", "version": 1}, "locators": ["records.0.value"]},
        {"text": '引号 "、反斜线 \\ 和\n换行', "bool": True, "none": None},
        {"nested": [{"n": -0.25e100, "values": [1, False, "\t", "\x00"]}]},
        {"literal": {"$ref": "literal business text", "properties": {"x": "word"}}},
    ],
)
def test_every_valid_argument_form_retains_exact_values(value: Any, escaped: bool) -> None:
    encoded = json.dumps(value, ensure_ascii=escaped, allow_nan=False)
    assert re.fullmatch(JSON_ARGUMENT_LEXEMES, " \n" + encoded + "\t")
    assert decode_json(encoded) == value


@pytest.mark.parametrize(
    "value",
    [
        '{"locators":["records.0.value",""record_count"]}',
        '{"value":"bad\\q"}',
        '{"value":unquoted}',
        '{"value":"literal\nnewline"}',
        "[]",
    ],
)
def test_observed_extra_quote_and_invalid_escapes_cannot_be_generated(value: str) -> None:
    assert re.fullmatch(JSON_ARGUMENT_LEXEMES, value) is None


def test_lexer_never_substitutes_for_complete_server_json_validation() -> None:
    # Tokens can be valid while separators or nesting are not. No normalization
    # or repair is performed by this provider-only constraint.
    value = '{"a": 1 "b": 2}'
    assert re.fullmatch(JSON_ARGUMENT_LEXEMES, value)
    with pytest.raises(JsonShapeError):
        decode_json(value)


def expanded(schema: dict[str, Any]) -> dict[str, Any]:
    """Independent reference expansion, retaining literal enum/const dictionaries."""
    from gridcrew_model_gateway.native_output import _schema_map

    def expand_ref(node: dict[str, Any]) -> dict[str, Any] | None:
        if set(node) == {"$ref"}:
            definition = schema["$defs"][node["$ref"].removeprefix("#/$defs/")]
            return cast(dict[str, Any], _schema_map(definition, expand_ref))
        return None

    return cast(
        dict[str, Any], _schema_map({k: v for k, v in schema.items() if k != "$defs"}, expand_ref)
    )


def test_single_use_factoring_preserves_shared_constraints_and_business_literals() -> None:
    schema = {
        "type": "object",
        "properties": {"a": {"$ref": "#/$defs/A"}, "b": {"$ref": "#/$defs/B"}},
        "$defs": {
            "A": {"type": "array", "items": {"$ref": "#/$defs/B"}},
            "B": {"type": "string", "enum": ["$ref", "literal", "#/$defs/Absent"]},
            "unused": {"const": {"$ref": "business value"}},
        },
    }
    original = copy.deepcopy(schema)
    compact = compact_single_use_definitions(schema)
    assert schema == original and expanded(compact) == expanded(original)
    assert len(json.dumps(compact)) < len(json.dumps(original))


@pytest.mark.parametrize("keyword", ["$id", "$anchor", "$dynamicRef", "$dynamicAnchor"])
def test_scoped_or_dynamic_schemas_are_never_relocated(keyword: str) -> None:
    schema = {"type": "object", keyword: "scope", "$defs": {"A": {"type": "string"}}}
    assert compact_single_use_definitions(schema) == schema


def test_recursive_and_sibling_reference_constraints_are_preserved() -> None:
    schema = {
        "$ref": "#/$defs/A",
        "minProperties": 1,
        "$defs": {"A": {"type": "object", "properties": {"next": {"$ref": "#/$defs/A"}}}},
    }
    assert compact_single_use_definitions(schema) == schema


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("descriptor", TARGETS, ids=lambda target: target["target_key"])
@pytest.mark.parametrize("repaired", [False, True])
def test_v26_preserves_business_input_and_all_existing_output_constraints(
    role: str, descriptor: dict[str, Any], repaired: bool
) -> None:
    fixture, approved = bound_fixture(role, version=27, case_id=f"{role}-N07")
    m = fixture.m

    def encode(version: int) -> dict[str, Any]:
        messages = m.composer.compose(
            m.request,
            m.release,
            m.prompt,
            m.sources,
            approved_case_input=approved,
            autonomy_policy=fixture.policy,
            governance_profile=cast(
                TrustedGovernanceProfile, f"gridcrew.model.trusted-governance.v{version}"
            ),
        )
        target = ModelTargetDescriptor.model_validate(descriptor)
        return cast(
            dict[str, Any],
            json.loads(
                _encode_text_chat_payload(
                    m.request,
                    target,
                    repair(messages) if repaired else messages,
                    regular_service_tier=True,
                )
            ),
        )

    before, after = encode(25), encode(26)
    old_messages, new_messages = expand(before["messages"]), expand(after["messages"])
    left, right = json.loads(old_messages[0]["content"]), json.loads(new_messages[0]["content"])
    left["governance"]["profile"] = "gridcrew.model.trusted-governance.v26"
    assert left == right and old_messages[1:] == new_messages[1:]
    old_format, new_format = before["response_format"], after["response_format"]
    if descriptor["target_key"].startswith("openai."):
        old_schema, new_schema = (
            value["json_schema"]["schema"] for value in (old_format, new_format)
        )

        def resolve(node: dict[str, Any]) -> dict[str, Any]:
            return _definition(new_schema, node) if "$ref" in node else node

        step = resolve(new_schema["properties"]["plan"]["items"])
        argument = resolve(step["properties"]["arguments_json"])
        assert argument.pop("pattern") == JSON_ARGUMENT_LEXEMES
        assert expanded(old_schema) == expanded(new_schema)
    else:
        assert old_format == new_format


@pytest.mark.parametrize("repaired", [False, True])
async def test_v26_independent_initial_and_repaired_history_remains_read_only(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    def configured(*, version: int) -> Any:
        fixture, approved = history_fixture(version=version)
        old = fixture.m.composer
        fixture.m.composer = ModelMessageComposer(
            tuple(CompiledModelOutput(ref, raw.encode()) for ref, raw in old._schemas.items()),
            agent_capabilities=tuple(old._agent_contracts.values()),
            compact_schema_annotations=old._compact_schema_annotations,
            governance_profile="gridcrew.model.trusted-governance.v26",
        )
        return fixture, approved

    monkeypatch.setattr(
        "tests.test_m3_prompt_v15_history_compatibility.history_fixture", configured
    )
    await check_history(monkeypatch, repaired, 27)
