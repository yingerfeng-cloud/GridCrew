"""Actual codecs and fixed software inputs; no live model or credentials."""

import copy
import json
from typing import Any

import pytest
from gridcrew_application.agent_decisions import decision_identity
from gridcrew_model_gateway.http_transport import (
    ModelTransportInputError,
    _encode_text_chat_payload,
)
from gridcrew_model_gateway.native_output import (
    NATIVE_OUTPUT_MARKER,
    NATIVE_OUTPUT_MODE,
    factor_native,
    kind_constrained_schema,
    native_schema,
    raw,
    schema_bytes,
)

from tests.test_m3_openai_provider import target
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture


def frames(version: int = 21) -> Any:
    fixture, approved = bound_fixture(version=version)
    m = fixture.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
    )
    return fixture, raw, json.loads(json.loads(raw)[0]["content"])


def test_v21_selects_strict_output_and_preserves_all_business_and_capability_values() -> None:
    fixture, raw, system = frames()
    assert system[NATIVE_OUTPUT_MARKER] == NATIVE_OUTPUT_MODE
    original = copy.deepcopy(system)
    body = json.loads(_encode_text_chat_payload(fixture.m.request, target(), raw))
    actual = json.loads(body["messages"][0]["content"])
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert "output_json_schema" not in actual and NATIVE_OUTPUT_MARKER not in actual
    assert actual["capabilities"] == system["capabilities"]
    ignored = {
        "profile",
        "output_json_schema",
        "schema_encoding",
        "schema_fragments",
        "schema_node_encoding",
        NATIVE_OUTPUT_MARKER,
    }
    assert {k: v for k, v in actual.items() if k not in ignored} == {
        k: v for k, v in system.items() if k not in ignored
    }
    assert all(system["schema_fragments"][k] == v for k, v in actual["schema_fragments"].items())
    for name in ("keys", "refs"):
        before, after = system["schema_node_encoding"][name], actual["schema_node_encoding"][name]
        assert len(before) == len(after)
        assert all(value is None or value == before[index] for index, value in enumerate(after))
    expected = decision_identity(fixture.m.request)
    schema = body["response_format"]["json_schema"]["schema"]
    identity = schema["$defs"][schema["properties"]["identity"]["$ref"].split("/")[-1]]
    for key in ("context_checksum", "release_checksum", "input_digest"):
        assert identity["properties"][key]["enum"] == [getattr(expected, key)]
    assert system == original


def test_legacy_prompt_keeps_json_mode_and_exact_message_bytes() -> None:
    fixture, raw, _ = frames(version=20)
    body = json.loads(_encode_text_chat_payload(fixture.m.request, target(), raw))
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"] == json.loads(raw)


def test_domestic_backup_keeps_complete_original_schema_and_omits_private_mode() -> None:
    from tests.fixtures.m3_model_sending import prepared_exchange

    fixture, raw, system = frames()
    prepared, _ = prepared_exchange()
    body = json.loads(_encode_text_chat_payload(fixture.m.request, prepared.target, raw))
    actual = json.loads(body["messages"][0]["content"])
    original = copy.deepcopy(system)
    del original[NATIVE_OUTPUT_MARKER]
    assert actual == original and "output_json_schema" in actual
    assert body["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("damage", ["mode", "identity", "fragment", "encoding", "contract"])
def test_invalid_native_projection_stops_before_wire_encoding(damage: str) -> None:
    fixture, raw, system = frames()
    if damage == "mode":
        system[NATIVE_OUTPUT_MARKER] = "unreviewed"
    elif damage == "identity":
        system["decision_identity"]["release_checksum"] = "f" * 64
    elif damage == "fragment":
        system["schema_fragments"].clear()
    elif damage == "encoding":
        system["schema_node_encoding"]["profile"] = "unreviewed"
    else:
        fixture.m.request = fixture.m.request.model_copy(
            update={
                "output_contract": fixture.m.request.output_contract.model_copy(
                    update={"checksum": "f" * 64},
                )
            },
        )
    value = json.loads(raw)
    value[0]["content"] = json.dumps(system)
    with pytest.raises(ModelTransportInputError, match="native_output_projection_invalid"):
        _encode_text_chat_payload(fixture.m.request, target(), json.dumps(value).encode())


def test_schema_literals_named_like_keywords_are_never_removed_or_reinterpreted() -> None:
    original = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "title": {"type": "string", "const": "literal"},
            "default": {"type": "string"},
            "description": {"type": "string"},
        },
        "required": ["title"],
        "title": "Schema annotation",
        "const": {"title": "literal", "default": "value", "description": "data"},
    }
    result = native_schema(original)
    assert set(result["properties"]) == {"title", "default", "description"}
    assert result["enum"] == [original["const"]]
    assert result["properties"]["title"]["enum"] == ["literal"]
    assert set(result["required"]) == set(result["properties"])


@pytest.mark.parametrize("native_arguments", [False, True])
def test_cached_schema_bytes_are_immutable_and_all_objects_are_closed(
    native_arguments: bool,
) -> None:
    expected = raw(
        factor_native(native_schema(kind_constrained_schema(native_arguments=native_arguments)))
    )
    assert schema_bytes(native_arguments=native_arguments) == expected
    schema = json.loads(expected)

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            assert not {"oneOf", "allOf", "discriminator"} & value.keys()
            if value.get("type") == "object":
                assert value["additionalProperties"] is False
                assert set(value["required"]) == set(value["properties"])
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(schema)
    schema.clear()
    assert schema_bytes(native_arguments=native_arguments) == expected
