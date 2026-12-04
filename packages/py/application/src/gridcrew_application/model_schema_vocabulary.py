"""Pure, versioned, reversible JSON Schema keyword encoding for model context."""

import copy
import json
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any, cast

from gridcrew_contracts.json_values import decode_json

from .model_schema_context import SCHEMA_FRAGMENT_ENCODING, validate_fragment_context

MODEL_VOCABULARY_PROFILE = "gridcrew.model.acceptance-context.v4"
SCHEMA_VOCABULARY_PROFILE = "gridcrew.json-schema.keyword-dictionary.v1"
_FRAGMENT_PROFILE = "gridcrew.model.acceptance-context.v3"
_DECODE = (
    "Restore aliases only at schema positions in roots and fragment values, then expand $s. "
    "Keep property/definition names and literal values unchanged."
)
_KEYWORDS: Mapping[str, str] = MappingProxyType(
    {
        "properties": "$p",
        "type": "$t",
        "additionalProperties": "$a",
        "required": "$q",
        "$defs": "$d",
        "$ref": "$r",
        "items": "$i",
        "anyOf": "$u",
        "minLength": "$l",
        "maxLength": "$L",
        "minimum": "$n",
        "maximum": "$N",
        "pattern": "$x",
        "format": "$f",
        "enum": "$e",
        "const": "$c",
        "allOf": "$b",
        "oneOf": "$o",
        "minItems": "$m",
        "maxItems": "$M",
        "exclusiveMinimum": "$g",
        "exclusiveMaximum": "$G",
        "minProperties": "$j",
        "maxProperties": "$J",
        "multipleOf": "$v",
        "not": "$z",
        "if": "$I",
        "then": "$h",
        "else": "$E",
        "propertyNames": "$P",
        "patternProperties": "$X",
        "dependentSchemas": "$D",
        "prefixItems": "$k",
        "contains": "$C",
        "unevaluatedProperties": "$U",
        "unevaluatedItems": "$V",
        "discriminator": "$Z",
    }
)
_MAPS = frozenset(
    {"properties", "patternProperties", "$defs", "definitions", "dependentSchemas", "dependencies"}
)
_LISTS = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})
_SINGLES = frozenset(
    {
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
)
_ANNOTATIONS = frozenset({"title", "description", "default", "examples", "$comment"})


def _bytes(value: object) -> bytes:
    try:
        return json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    except (TypeError, ValueError, UnicodeError, RecursionError) as error:
        raise ValueError("Schema context must be bounded JSON") from error


def _bounded_copy(value: object) -> Any:
    return decode_json(_bytes(value), max_bytes=65536, max_depth=32, max_nodes=8192)


def _child(keyword: str, value: Any, visit: Callable[[Any], Any]) -> Any:
    if keyword in _MAPS and isinstance(value, dict):
        return {name: visit(schema) for name, schema in value.items()}
    if isinstance(value, list) and (keyword in _LISTS or keyword == "items"):
        return [visit(schema) for schema in value]
    if keyword in _SINGLES and isinstance(value, dict):
        return visit(value)
    return copy.deepcopy(value)


def minimal_schema_context(schema: dict[str, Any]) -> dict[str, Any]:
    """Remove nonvalidation annotations only where a JSON Schema can occur.

    Map member names and application data inside const/enum/default/examples are
    never interpreted as schema keywords. Dropped annotation values are not visited.
    """
    original = _bounded_copy(schema)
    if not isinstance(original, dict):
        raise ValueError("Schema context requires an object schema")

    def strip(node: Any) -> Any:
        if not isinstance(node, dict):
            return copy.deepcopy(node)
        return {
            key: _child(key, value, strip) for key, value in node.items() if key not in _ANNOTATIONS
        }

    return cast(dict[str, Any], strip(original))


def schema_annotations_context(schema: dict[str, Any]) -> dict[str, Any]:
    """Named entry point for the new minimal annotation view; old views stay fixed."""
    return minimal_schema_context(schema)


def _transform(node: Any, mapping: Mapping[str, str], *, decode: bool = False) -> Any:
    if not isinstance(node, dict):
        return copy.deepcopy(node)
    result: dict[str, Any] = {}
    for key, value in node.items():
        reserved = key != "$s" and len(key) == 2 and key.startswith("$")
        if reserved and (not decode or key not in mapping):
            raise ValueError("Reserved or unknown schema keyword alias")
        original = mapping.get(key, key) if decode else key
        target = original if decode else mapping.get(key, key)
        if target in result:
            raise ValueError("Ambiguous schema keyword alias collision")
        result[target] = _child(
            original, value, lambda child: _transform(child, mapping, decode=decode)
        )
    return result


def _roots(system: Mapping[str, Any]) -> list[dict[str, Any]]:
    capabilities = system.get("capabilities")
    if not isinstance(capabilities, list) or any(not isinstance(cap, dict) for cap in capabilities):
        raise ValueError("Schema vocabulary requires complete capability schemas")
    roots = [system.get("output_json_schema")]
    for capability in capabilities:
        roots.extend((capability.get("input_json_schema"), capability.get("output_json_schema")))
    if any(not isinstance(root, dict) for root in roots):
        raise ValueError("Schema vocabulary requires object schema roots")
    return cast(list[dict[str, Any]], roots)


def _map_context(system: dict[str, Any], mapping: Mapping[str, str], *, decode: bool) -> None:
    roots = [_transform(root, mapping, decode=decode) for root in _roots(system)]
    pool = system.get("schema_fragments")
    if not isinstance(pool, dict) or any(not isinstance(schema, dict) for schema in pool.values()):
        raise ValueError("Schema vocabulary requires a fragment inventory")
    system["output_json_schema"] = roots[0]
    for index, capability in enumerate(system["capabilities"]):
        capability["input_json_schema"], capability["output_json_schema"] = roots[
            1 + 2 * index : 3 + 2 * index
        ]
    system["schema_fragments"] = {
        name: _transform(schema, mapping, decode=decode) for name, schema in pool.items()
    }


def _validate_v3(system: Mapping[str, Any]) -> None:
    if "schema_vocabulary" in system or _bytes(system.get("schema_encoding")) != _bytes(
        dict(SCHEMA_FRAGMENT_ENCODING)
    ):
        raise ValueError("Unknown schema fragment context")
    validate_fragment_context(system)


def _encode(system: Mapping[str, Any], keywords: Mapping[str, str]) -> dict[str, Any]:
    result = copy.deepcopy(dict(system))
    _map_context(result, keywords, decode=False)
    result["profile"] = MODEL_VOCABULARY_PROFILE
    result["schema_vocabulary"] = {
        "profile": SCHEMA_VOCABULARY_PROFILE,
        "aliases": {alias: keyword for keyword, alias in keywords.items()},
        "decode": _DECODE,
    }
    return result


def _wire_cost(system: Mapping[str, Any], keywords: Mapping[str, str]) -> int:
    # System JSON is string content inside messages. Provider serialization has
    # this same single extra escaping layer; the remaining wire bytes are fixed.
    return len(_bytes(_bytes(_encode(system, keywords)).decode()))


def _select(system: Mapping[str, Any]) -> dict[str, str]:
    empty_cost = _wire_cost(system, {})
    selected = {
        keyword: alias
        for keyword, alias in _KEYWORDS.items()
        if _wire_cost(system, {keyword: alias}) < empty_cost
    }
    # Include metadata overhead and require each stored entry to lower total
    # escaped wire bytes. Iteration order is part of this versioned representation.
    while selected:
        full_cost = _wire_cost(system, selected)
        for keyword in selected:
            smaller = {key: alias for key, alias in selected.items() if key != keyword}
            if _wire_cost(system, smaller) <= full_cost:
                selected = smaller
                break
        else:
            break
    return selected


def vocabulary_context(system_v3: Mapping[str, Any]) -> dict[str, Any]:
    """Encode an already factored canonical v3 context without losing schema data."""
    system = cast(dict[str, Any], _bounded_copy(dict(system_v3)))
    _validate_v3(system)
    encoded = _encode(system, _select(system))
    _bounded_copy(encoded)
    return encoded


def expand_vocabulary_context(system_v4: Mapping[str, Any]) -> dict[str, Any]:
    """Restore exact v3 bytes, rejecting unknown or noncanonical representations."""
    system = cast(dict[str, Any], _bounded_copy(dict(system_v4)))
    original_bytes = _bytes(system)
    metadata = system.get("schema_vocabulary")
    if system.get("profile") != MODEL_VOCABULARY_PROFILE or not isinstance(metadata, dict):
        raise ValueError("Unknown schema vocabulary context")
    aliases = metadata.get("aliases")
    if not isinstance(aliases, dict) or any(
        not isinstance(keyword, str) or _KEYWORDS.get(keyword) != alias
        for alias, keyword in aliases.items()
    ):
        raise ValueError("Unknown schema keyword dictionary")
    _map_context(system, aliases, decode=True)
    system.pop("schema_vocabulary")
    system["profile"] = _FRAGMENT_PROFILE
    _validate_v3(system)
    canonical = _encode(system, _select(system))
    # Ordered JSON bytes distinguish bool/int/float and preserve exact field order.
    if _bytes(canonical) != original_bytes:
        raise ValueError("Schema vocabulary is not the exact canonical representation")
    return system
