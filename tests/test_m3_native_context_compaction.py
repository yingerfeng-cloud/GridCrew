"""Independent inverse checks for the v9 metadata codec; no model or network."""

import copy
import json
from typing import Any

import pytest
from gridcrew_application.model_context_v5 import ordered_schema_context
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload
from gridcrew_model_gateway.native_context import compact_context
from gridcrew_model_gateway.native_output import NATIVE_OUTPUT_MARKER

from tests.fixtures.m3_model_sending import prepared_exchange
from tests.test_m3_model_context_v5 import system
from tests.test_m3_native_catalog_output import definition, exact_objects
from tests.test_m3_openai_provider import target
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture

MAPS = {"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"}
ARRAYS = {"allOf", "anyOf", "oneOf", "prefixItems"}
SINGLES = {
    "items",
    "additionalProperties",
    "contains",
    "not",
    "if",
    "then",
    "else",
    "propertyNames",
    "unevaluatedProperties",
    "unevaluatedItems",
    "additionalItems",
}


def expanded_roots(context: dict[str, Any]) -> list[Any]:
    metadata = context["schema_node_encoding"]

    def decode(node: Any) -> Any:
        if isinstance(node, bool):
            return node
        symbols = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-_"
        result = {
            metadata["keys"][symbols.index(code)]: copy.deepcopy(value)
            for code, value in zip(node[0], node[1:], strict=True)
        }
        if set(result) == {"$s"}:
            return decode(context["schema_fragments"][result["$s"]])
        for key, value in result.items():
            if key == "$ref":
                result[key] = metadata["refs"][value]
            elif key == "type":
                result[key] = (
                    [metadata["types"][v] for v in value]
                    if isinstance(value, list)
                    else metadata["types"][value]
                )
            elif key in MAPS:
                result[key] = {name: decode(child) for name, child in value.items()}
            elif key in ARRAYS:
                result[key] = [decode(child) for child in value]
            elif key in SINGLES:
                result[key] = (
                    [decode(child) for child in value]
                    if key == "items"
                    and isinstance(value, list)
                    and (not value or not isinstance(value[0], str))
                    else decode(value)
                )
        if result.get("required") is True:
            result["required"] = list(result["properties"])
        return result

    def inline(node: Any, definitions: dict[str, Any]) -> Any:
        if not isinstance(node, dict):
            return node
        definitions = {**definitions, **node.get("$defs", {}), **node.get("definitions", {})}
        if "$ref" in node:
            prefix = "#/$defs/" if node["$ref"].startswith("#/$defs/") else "#/definitions/"
            name = node["$ref"][len(prefix) :].replace("~1", "/").replace("~0", "~")
            return inline(definitions[name], definitions)
        result = {
            key: copy.deepcopy(v) for key, v in node.items() if key not in {"$defs", "definitions"}
        }
        for key, value in result.items():
            if key in MAPS:
                result[key] = {name: inline(child, definitions) for name, child in value.items()}
            elif key in ARRAYS or (key == "items" and isinstance(value, list)):
                result[key] = [inline(child, definitions) for child in value]
            elif key in SINGLES:
                result[key] = inline(value, definitions)
        return result

    caps = context["capabilities"]
    if isinstance(caps, dict):
        caps = [dict(zip(caps["columns"], row, strict=True)) for row in caps["rows"]]
    roots = [context["output_json_schema"]] if "output_json_schema" in context else []
    roots += [cap[field] for cap in caps for field in ("input_json_schema", "output_json_schema")]
    values = [decode(root) for root in roots]
    return [
        inline(node, {**node.get("$defs", {}), **node.get("definitions", {})}) for node in values
    ]


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("backup", [False, True])
def test_v9_preserves_all_capability_constraints_inputs_and_policy(role: str, backup: bool) -> None:
    fixture, approved = bound_fixture(role, version=22, case_id=f"{role}-N08")
    m = fixture.m
    original = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile="gridcrew.model.trusted-governance.v8",
    )
    encoded = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile="gridcrew.model.trusted-governance.v9",
    )
    before, messages = json.loads(original), json.loads(encoded)
    assert before[1:] == messages[1:]
    old, system = json.loads(before[0]["content"]), json.loads(messages[0]["content"])
    old["governance"]["profile"] = "gridcrew.model.trusted-governance.v9"
    assert old == system  # Same complete prompt, policy, catalog and logical input.
    selected = prepared_exchange(primary=False)[0].target if backup else target()
    body = json.loads(_encode_text_chat_payload(m.request, selected, encoded))
    actual = json.loads(body["messages"][0]["content"])
    if backup:
        assert expanded_roots(actual) == expanded_roots(system)
        assert body["response_format"] == {"type": "json_object"}
    else:
        assert expanded_roots(actual) == expanded_roots(system)[1:]
        schema = body["response_format"]["json_schema"]["schema"]
        assert exact_objects(schema, schema["properties"]["position_reference"]) == [
            m.release.content.position.model_dump(mode="json")
        ]
        for reference in (
            definition(schema, schema["properties"]["selected_skill"]["anyOf"][0]),
            definition(
                schema,
                definition(schema, schema["properties"]["plan"]["items"])["properties"][
                    "capability"
                ],
            ),
        ):
            assert exact_objects(schema, reference["properties"]["scope"]) == [
                system["reference_defaults"]["scope"]
            ]
        assert "reference_defaults" not in actual
    assert actual["governance"] == system["governance"]
    assert actual["instructions"] == system["instructions"]
    assert NATIVE_OUTPUT_MARKER not in actual
    assert "required=true" in actual["schema_node_encoding"]["decode"]
    table = actual["capabilities"]
    caps = (
        [dict(zip(table["columns"], row, strict=True)) for row in table["rows"]]
        if isinstance(table, dict)
        else table
    )
    for before_cap, after_cap in zip(system["capabilities"], caps, strict=True):
        for key in ("reference", "input_schema_checksum", "binding_id", "effect"):
            assert after_cap[key] == before_cap[key]


@pytest.mark.parametrize("names", [["second", "first"], ["first"], []])
def test_required_marker_preserves_order_and_partial_lists(names: list[str]) -> None:
    original = ordered_schema_context(
        system(
            {
                "type": "object",
                "properties": {"second": {"type": "string"}, "first": {"type": "integer"}},
                "required": names,
                "const": {
                    "required": True,
                    "$ref": "#/$defs/Literal",
                    "properties": {"type": "literal"},
                },
            }
        )
    )
    actual = compact_context(original)
    assert expanded_roots(actual) == expanded_roots(original)
    assert actual["untouched"] == original["untouched"]


def test_definition_aliases_cannot_rebind_unresolved_or_external_references() -> None:
    for reference in (
        "https://invalid.example/schema",
        "#/$defs/Absent",
        "#/$defs/Name/properties/x",
    ):
        original = ordered_schema_context(
            system({"$defs": {"LongName": {"type": "string"}}, "$ref": reference})
        )
        assert compact_context(original) == original


def test_definition_aliases_preserve_escaped_names_and_business_literals() -> None:
    original = ordered_schema_context(
        system(
            {
                "$defs": {"Business/A~B": {"type": "string", "enum": ["$ref", "Business/A~B"]}},
                "properties": {"$ref": {"$ref": "#/$defs/Business~1A~0B"}},
                "required": ["$ref"],
                "const": {"$defs": {"Business/A~B": "literal"}, "$ref": "#/$defs/Business~1A~0B"},
            }
        )
    )
    actual = compact_context(original)
    assert expanded_roots(actual) == expanded_roots(original)
