"""Native schema reuse preserves ordered bytes, literals and request isolation."""

import copy
import json
from typing import Any

import pytest
from gridcrew_model_gateway import native_output as native


def schema() -> dict[str, Any]:
    item = {
        "type": "object",
        "properties": {"value": {"type": "string", "minLength": 3}},
        "required": ["value"],
        "additionalProperties": False,
        "description": "Preserve this complete annotation. " * 8,
    }
    return {
        "$defs": {},
        "type": "object",
        "properties": {"left": item, "right": copy.deepcopy(item)},
        "additionalProperties": False,
        "const": {"$ref": "literal", "properties": {"type": ["data"]}},
    }


@pytest.fixture(autouse=True)
def empty_native_schema_cache() -> Any:
    native._factor_native_bytes.cache_clear()
    yield
    native._factor_native_bytes.cache_clear()


def test_exact_native_schema_is_materialized_once_with_independent_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = schema()
    original = copy.deepcopy(source)
    compute = native._factor_native
    expected = native.raw(compute(source))
    calls = 0

    def count(value: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return compute(value)

    monkeypatch.setattr(native, "_factor_native", count)
    for _ in range(180):
        result = native.factor_native(source)
        assert native.raw(result) == expected
        result["$defs"].clear()
        result["const"]["properties"]["type"].append("caller mutation")
    assert calls == 1 and source == original
    assert native.raw(native.factor_native(source)) == expected
    source["properties"]["left"]["properties"]["value"]["minLength"] = 4
    assert native.raw(native.factor_native(source)) != expected
    assert calls == 2


def test_native_cache_is_finite_and_preserves_complete_input_order() -> None:
    for number in range(40):
        native.factor_native({"$defs": {}, "const": number})
    info = native._factor_native_bytes.cache_info()
    assert info.maxsize == 32 and info.currsize == 32
    first = {"$defs": {}, "type": "string", "minLength": 2}
    reordered = {"minLength": 2, "type": "string", "$defs": {}}
    assert native.raw(native.factor_native(first)) == native.raw(first)
    assert native.raw(native.factor_native(reordered)) == native.raw(reordered)
    assert native._factor_native_bytes.cache_info().misses == 42


def test_large_schema_keeps_legacy_result_without_retaining_it_in_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = {"$defs": {}, "const": "x" * 65536}
    expected = native.raw(native._factor_native(source))

    def forbidden(_: bytes) -> bytes:
        raise AssertionError("Oversized schemas must not enter the bounded cache")

    monkeypatch.setattr(native, "_factor_native_bytes", forbidden)
    assert native.raw(native.factor_native(source)) == expected


def test_schema_traversal_copies_literal_once_without_interpreting_its_keywords(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    literal = {"$ref": "literal", "properties": {"type": ["unmodified"]}}
    source: dict[str, Any] = {"const": literal}
    for _ in range(16):
        source = {"type": "object", "properties": {"next": source}}
    original = copy.deepcopy(source)
    deepcopy = copy.deepcopy
    copies = 0

    def count(value: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal copies
        if value is literal:
            copies += 1
        return deepcopy(value, *args, **kwargs)

    monkeypatch.setattr(native.copy, "deepcopy", count)
    result = native._schema_map(source, lambda _: None)
    assert native.raw(result) == native.raw(original)
    assert copies == 1
    leaf = result
    for _ in range(16):
        leaf = leaf["properties"]["next"]
    leaf["const"]["properties"]["type"].append("caller mutation")
    assert source == original


def test_schema_traversal_keeps_original_visitor_order_for_factoring_ties() -> None:
    source = {
        "items": {"marker": "item"},
        "allOf": [{"marker": "union"}],
        "$defs": {"D": {"marker": "definition"}},
        "properties": {"P": {"marker": "property"}},
        "marker": "root",
    }
    visited = []

    def visit(node: dict[str, Any]) -> None:
        visited.append(node["marker"])

    assert native.raw(native._schema_map(source, visit)) == native.raw(source)
    assert visited == ["root", "property", "definition", "union", "item"]


def test_warm_schema_cache_does_not_reuse_prior_request_identity() -> None:
    from gridcrew_model_gateway.http_transport import (
        ModelTransportInputError,
        _encode_text_chat_payload,
    )

    from tests.test_m3_native_model_output import frames
    from tests.test_m3_openai_provider import target

    fixture, messages, system = frames(version=26)
    native.encode_native_output(fixture.m.request, target(), json.loads(messages))
    system["decision_identity"]["release_checksum"] = "f" * 64
    damaged = json.loads(messages)
    damaged[0]["content"] = json.dumps(system)
    with pytest.raises(ValueError, match="native_output_identity_mismatch"):
        native.encode_native_output(fixture.m.request, target(), damaged)
    # The public transport must continue classifying this as an input refusal.
    with pytest.raises(ModelTransportInputError, match="native_output_projection_invalid"):
        _encode_text_chat_payload(fixture.m.request, target(), json.dumps(damaged).encode())
