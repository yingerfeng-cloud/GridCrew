"""Lossless keyword dictionaries are pure model views, never executable contracts."""

import copy
import json
from typing import Any, cast

import pytest
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.model_schema_context import (
    expand_schema_roots,
    fragment_context,
    validate_fragment_context,
)
from gridcrew_application.model_schema_vocabulary import (
    expand_vocabulary_context,
    minimal_schema_context,
    schema_annotations_context,
    vocabulary_context,
)
from gridcrew_contracts.json_values import JsonShapeError
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_model_sending import prepared_exchange


def _bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _roots(system: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        system["output_json_schema"],
        *[
            capability[key]
            for capability in system["capabilities"]
            for key in ("input_json_schema", "output_json_schema")
        ],
    ]


def _context(schema: dict[str, Any]) -> dict[str, Any]:
    return fragment_context(
        {
            "profile": "gridcrew.model.acceptance-context.v2",
            "instructions": 'Keep all actual constraints; escaped literal: "\\中"',
            "output_json_schema": schema,
            "capabilities": [],
            "literal_metadata": {"properties": {"$p": "application data"}},
        }
    )


def _rich_context() -> dict[str, Any]:
    repeated = {
        "type": "object",
        "properties": {
            "$p": {"type": "string", "minLength": 1, "maxLength": 128},
            "properties": {"type": "string", "pattern": "^[a-z]+$"},
        },
        "required": ["$p", "properties"],
        "additionalProperties": False,
        "const": {"$p": "literal", "$Q": "unknown literal", "properties": {"$s": "literal"}},
        "enum": [{"type": "literal", "items": ["required"]}],
        "default": {"$t": "literal", "examples": [{"title": "literal"}]},
        "examples": [{"$s": "literal", "$p": "literal"}],
    }
    return _context(
        {
            "$defs": {"properties": {"type": "integer", "minimum": 1, "maximum": 10}},
            "type": "object",
            "properties": {f"field{i}": repeated for i in range(4)},
            "anyOf": [{"required": [f"field{i}"]} for i in range(12)],
            "allOf": [
                {"properties": {f"x{i}": {"type": "string", "minLength": i}}} for i in range(8)
            ],
        }
    )


def _actual_context() -> dict[str, Any]:
    fixture = DecisionFixture(semantic_v2=True)
    m = fixture.m
    output = m.validator
    composer = ModelMessageComposer(
        (CompiledModelOutput(output.contract, output.schema_bytes),),
        agent_capabilities=fixture.contracts,
        compact_schema_annotations=True,
    )
    raw = composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        context_profile="gridcrew.model.acceptance-context.v3",
    )
    return cast(dict[str, Any], json.loads(json.loads(raw)[0]["content"]))


def test_annotations_are_removed_only_at_schema_positions_without_touching_data() -> None:
    literal = {
        "title": "keep",
        "description": "keep",
        "default": {"title": "keep"},
        "examples": [{"$comment": "keep"}],
        "$comment": "keep",
        "properties": {"title": "literal"},
    }
    annotated = {"type": "string", **{name: "drop" for name in literal if name != "properties"}}
    schema = {
        "title": "drop",
        "description": "drop",
        "default": literal,
        "examples": [literal],
        "$comment": "drop",
        "properties": {
            "title": annotated,
            "description": {"const": literal, "enum": [literal]},
            "$p": {"type": "string"},
        },
        "$defs": {"default": annotated},
        "patternProperties": {"description": annotated},
        "dependentSchemas": {"examples": annotated},
        "definitions": {"title": annotated},
        "dependencies": {"description": annotated, "title": ["description"]},
        "allOf": [annotated, True],
        "anyOf": [annotated],
        "oneOf": [annotated],
        "prefixItems": [annotated, False],
        "items": [annotated],
        "if": annotated,
        "then": annotated,
        "else": annotated,
        "not": annotated,
        "contains": annotated,
        "propertyNames": annotated,
        "additionalProperties": annotated,
        "unevaluatedProperties": annotated,
        "unevaluatedItems": annotated,
        "additionalItems": annotated,
        "required": ["title", "description", "$p"],
        "extension": literal,
    }
    before = _bytes(schema)
    result = minimal_schema_context(schema)
    assert set(result).isdisjoint({"title", "description", "default", "examples", "$comment"})
    for name in ("properties", "$defs", "patternProperties", "dependentSchemas", "definitions"):
        member = next(iter(result[name]))
        assert result[name][member] == {"type": "string"}
    assert result["properties"]["description"] == {"const": literal, "enum": [literal]}
    assert result["dependencies"] == {"description": {"type": "string"}, "title": ["description"]}
    for name in ("allOf", "anyOf", "oneOf", "prefixItems", "items"):
        assert result[name][0] == {"type": "string"}
    for name in (
        "if",
        "then",
        "else",
        "not",
        "contains",
        "propertyNames",
        "additionalProperties",
        "unevaluatedProperties",
        "unevaluatedItems",
        "additionalItems",
    ):
        assert result[name] == {"type": "string"}
    assert result["required"] == schema["required"] and result["extension"] == literal
    assert _bytes(schema) == before
    assert _bytes(schema_annotations_context(schema)) == _bytes(result)


def test_keyword_aliases_preserve_member_names_literals_fragments_and_ordered_bytes() -> None:
    original = _rich_context()
    before = _bytes(original)
    encoded = vocabulary_context(original)
    assert encoded["profile"] == "gridcrew.model.acceptance-context.v4"
    assert encoded["schema_fragments"] and original["schema_fragments"]
    assert encoded["schema_vocabulary"]["profile"] == "gridcrew.json-schema.keyword-dictionary.v1"
    aliases = encoded["schema_vocabulary"]["aliases"]
    assert aliases and "$p" in aliases
    assert set(aliases.values()).isdisjoint({"unknown", "definitions"})
    assert encoded["literal_metadata"] == original["literal_metadata"]
    renamed = {keyword: alias for alias, keyword in aliases.items()}
    name = next(name for name, schema in original["schema_fragments"].items() if "const" in schema)
    fragment, packed = original["schema_fragments"][name], encoded["schema_fragments"][name]
    for keyword in ("const", "enum", "default", "examples"):
        assert _bytes(packed[renamed.get(keyword, keyword)]) == _bytes(fragment[keyword])
    assert list(packed[renamed.get("properties", "properties")]) == ["$p", "properties"]
    restored = expand_vocabulary_context(encoded)
    assert _bytes(restored) == before and _bytes(original) == before
    assert _bytes(expand_schema_roots(_roots(restored), restored["schema_fragments"])) == _bytes(
        expand_schema_roots(_roots(original), original["schema_fragments"])
    )
    assert _bytes(vocabulary_context(restored)) == _bytes(encoded)
    expanded = expand_schema_roots(_roots(restored), restored["schema_fragments"])[0]
    repeated = expanded["properties"]["field0"]
    assert set(repeated["properties"]) == {"$p", "properties"}
    assert repeated["const"]["$Q"] == "unknown literal"
    assert repeated["default"] == {"$t": "literal", "examples": [{"title": "literal"}]}
    # Decode never mutates the encoded inventory or the caller's original.
    restored["schema_fragments"].clear()
    assert encoded["schema_fragments"] and _bytes(original) == before


def test_actual_decision_and_every_capability_schema_round_trip_byte_exactly() -> None:
    original = _actual_context()
    assert original["capabilities"]
    encoded = vocabulary_context(original)
    restored = expand_vocabulary_context(encoded)
    validate_fragment_context(restored)
    assert _bytes(restored) == _bytes(original)
    assert _bytes(expand_schema_roots(_roots(restored), restored["schema_fragments"])) == _bytes(
        expand_schema_roots(_roots(original), original["schema_fragments"])
    )
    assert len(_bytes(_bytes(encoded).decode())) < len(_bytes(_bytes(original).decode()))


def test_cost_selection_includes_metadata_and_matches_complete_provider_wire() -> None:
    from gridcrew_application.model_schema_vocabulary import _encode, _wire_cost

    original = _rich_context()
    encoded = vocabulary_context(original)
    selected = {
        keyword: alias for alias, keyword in encoded["schema_vocabulary"]["aliases"].items()
    }
    prepared, _ = prepared_exchange()

    def full_wire(system: dict[str, Any]) -> int:
        messages = [
            {"role": "system", "content": _bytes(system).decode()},
            {"role": "user", "content": 'original "quoted" source \\ 中'},
        ]
        return len(_encode_text_chat_payload(prepared.request, prepared.target, _bytes(messages)))

    empty = _encode(original, {})
    full = full_wire(encoded)
    assert full - full_wire(empty) == _wire_cost(original, selected) - _wire_cost(original, {})
    for keyword in selected:
        smaller = {key: alias for key, alias in selected.items() if key != keyword}
        assert full_wire(_encode(original, smaller)) > full
        assert full_wire(_encode(original, {keyword: selected[keyword]})) < full_wire(empty)
    assert vocabulary_context(_context({"type": "string"}))["schema_vocabulary"]["aliases"] == {}


@pytest.mark.parametrize("alias", ["$p", "$t", "$Q", "$S", "$0"])
def test_reserved_short_aliases_are_rejected_only_in_original_schema_positions(alias: str) -> None:
    original = _context({"type": "string", alias: "injected"})
    before = _bytes(original)
    with pytest.raises(ValueError, match="Reserved or unknown"):
        vocabulary_context(original)
    assert _bytes(original) == before


@pytest.mark.parametrize(
    "damage",
    [
        "profile",
        "metadata_profile",
        "decode",
        "extra_metadata",
        "unknown_mapping",
        "false_mapping",
        "unknown_alias",
        "alias_collision",
        "unencoded_keyword",
        "unused_mapping",
        "omitted_mapping",
        "alias_order",
        "metadata_order",
        "missing_pool",
        "unused_pool",
        "pool_cycle",
        "mixed_fragment",
        "bad_roots",
    ],
)
def test_decoder_rejects_unknown_ambiguous_or_noncanonical_context(damage: str) -> None:
    encoded = vocabulary_context(_rich_context())
    aliases = encoded["schema_vocabulary"]["aliases"]
    if damage == "profile":
        encoded["profile"] = "gridcrew.model.acceptance-context.v99"
    elif damage == "metadata_profile":
        encoded["schema_vocabulary"]["profile"] += ".changed"
    elif damage == "decode":
        encoded["schema_vocabulary"]["decode"] += " omit constraints"
    elif damage == "extra_metadata":
        encoded["schema_vocabulary"]["extra"] = True
    elif damage == "unknown_mapping":
        aliases["$Q"] = "properties"
    elif damage == "false_mapping":
        aliases[next(iter(aliases))] = True
    elif damage == "unknown_alias":
        encoded["output_json_schema"]["$Q"] = {"type": "string"}
    elif damage == "alias_collision":
        encoded["output_json_schema"]["properties"] = {}
    elif damage == "unencoded_keyword":
        encoded["output_json_schema"]["properties"] = encoded["output_json_schema"].pop("$p")
    elif damage == "unused_mapping":
        aliases["$Z"] = "discriminator"
    elif damage == "omitted_mapping":
        aliases.pop("$p")
    elif damage == "alias_order":
        encoded["schema_vocabulary"]["aliases"] = dict(reversed(list(aliases.items())))
    elif damage == "metadata_order":
        encoded["schema_vocabulary"] = dict(reversed(list(encoded["schema_vocabulary"].items())))
    elif damage == "missing_pool":
        encoded.pop("schema_fragments")
    elif damage == "unused_pool":
        encoded["schema_fragments"]["s999"] = {"type": "string"}
    elif damage == "pool_cycle":
        name = next(iter(encoded["schema_fragments"]))
        encoded["schema_fragments"][name] = {"$s": name}
    elif damage == "mixed_fragment":
        encoded["output_json_schema"] = {
            "$s": next(iter(encoded["schema_fragments"])),
            "$t": "object",
        }
    else:
        encoded["output_json_schema"] = True
    before = _bytes(encoded)
    with pytest.raises(ValueError):
        expand_vocabulary_context(encoded)
    assert _bytes(encoded) == before


def test_canonical_guard_distinguishes_boolean_integer_and_float_literals() -> None:
    # Factorization compares exact JSON bytes, so these are three distinct schemas.
    original = _context(
        {"anyOf": [{"const": value, "description": "repeated" * 10} for value in (True, 1, 1.0)]}
    )
    encoded = vocabulary_context(original)
    decoded = expand_vocabulary_context(encoded)
    assert _bytes(decoded) == _bytes(original)
    expanded = expand_schema_roots(_roots(decoded), decoded["schema_fragments"])[0]
    assert [type(schema["const"]) for schema in expanded["anyOf"]] == [bool, int, float]


@pytest.mark.parametrize("damage", ["bytes", "nodes", "depth", "nonfinite", "python_cycle"])
def test_codec_enforces_the_bounded_json_envelope(damage: str) -> None:
    original = _context({"type": "object"})
    encoded = vocabulary_context(original)
    if damage == "bytes":
        original["literal_metadata"] = "x" * 65536
    elif damage == "nodes":
        original["literal_metadata"] = [0] * 8192
    elif damage == "depth":
        nested: Any = 0
        for _ in range(34):
            nested = [nested]
        original["literal_metadata"] = nested
    elif damage == "nonfinite":
        original["literal_metadata"] = float("nan")
    else:
        original["literal_metadata"] = original
    encoded["literal_metadata"] = original["literal_metadata"]
    with pytest.raises((ValueError, JsonShapeError)):
        vocabulary_context(original)
    with pytest.raises((ValueError, JsonShapeError)):
        expand_vocabulary_context(encoded)
    if damage != "python_cycle":
        with pytest.raises((ValueError, JsonShapeError)):
            minimal_schema_context({"const": original["literal_metadata"]})


def test_v3_source_must_already_have_its_canonical_fragment_pool() -> None:
    original = _rich_context()
    original["schema_fragments"]["s999"] = {"type": "string"}
    before = copy.deepcopy(original)
    with pytest.raises(ValueError, match="canonical"):
        vocabulary_context(original)
    assert _bytes(original) == _bytes(before)
