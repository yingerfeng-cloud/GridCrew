"""Lossless ordered schema nodes; business values and full references are untouched."""

import copy
import json
from collections.abc import Mapping
from typing import Any, cast

from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.json_values import decode_json

from .model_schema_context import validate_fragment_context

MODEL_CONTEXT_V5 = "gridcrew.model.acceptance-context.v5"
MODEL_CONTEXT_V6 = "gridcrew.model.acceptance-context.v6"
_PROFILE = "gridcrew.json-schema.ordered-nodes.v1"
_SYMBOLS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-_"
_TYPES = ("null", "boolean", "object", "array", "number", "integer", "string")
_MAPS = frozenset({"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"})
_ARRAYS = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})
_SINGLE = frozenset(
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
_DECODE = (
    "Schema node=[key-code string,values...]; code symbols 0-9A-Za-z-_ index keys. "
    "type codes index types; $ref codes index refs. Decode only schema positions; "
    "keep property/definition names and literal values unchanged, then expand $s."
)
_REF_FIELDS = ("kind", "scope", "object_id", "version", "checksum", "schema_version")
_REF_EXPAND = (
    "Merge reference_defaults with each position_reference/capability.reference entry. "
    "Output full references."
)


def native_argument_context(system_v5: Mapping[str, Any]) -> dict[str, Any]:
    """Opt new V3 requests into catalog argument keys; retain the V5 codec intact."""
    value = _copy(dict(system_v5))
    if (
        value.get("profile") != MODEL_CONTEXT_V5
        or value.get("_gridcrew_output_mode") != "protocol_native_v1"
        or not isinstance(value.get("output_contract"), dict)
        or value["output_contract"].get("schema_key") != "gridcrew.agent.acceptance-decision.v3"
    ):
        raise ValueError("Catalog argument keys require the explicit native V3 context")
    value["profile"] = MODEL_CONTEXT_V6
    value["_gridcrew_output_mode"] = "protocol_native_v2"
    return value


def expand_native_argument_context(system_v6: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the new marker before using the unchanged ordered-schema decoder."""
    value = _copy(dict(system_v6))
    if (
        value.get("profile") != MODEL_CONTEXT_V6
        or value.get("_gridcrew_output_mode") != "protocol_native_v2"
    ):
        raise ValueError("Unknown native argument context")
    value["profile"] = MODEL_CONTEXT_V5
    value["_gridcrew_output_mode"] = "protocol_native_v1"
    # This checks the exact compiled V3 contract too, without rewriting business values.
    native_argument_context(value)
    return expand_ordered_schema_context(value)


def _bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _copy(value: object) -> dict[str, Any]:
    result = decode_json(_bytes(value), max_bytes=65536, max_depth=32, max_nodes=8192)
    if not isinstance(result, dict):
        raise ValueError("Context requires a bounded object")
    return cast(dict[str, Any], result)


def _roots(system: dict[str, Any]) -> list[Any]:
    capabilities = system.get("capabilities")
    pool = system.get("schema_fragments")
    if (
        not isinstance(capabilities, list)
        or any(not isinstance(c, dict) for c in capabilities)
        or not isinstance(pool, dict)
    ):
        raise ValueError("Ordered nodes require complete capabilities and schema fragments")
    return [
        system["output_json_schema"],
        *(v for c in capabilities for v in (c["input_json_schema"], c["output_json_schema"])),
        *pool.values(),
    ]


def _replace_roots(system: dict[str, Any], roots: list[Any]) -> None:
    system["output_json_schema"] = roots[0]
    n = 1
    for capability in system["capabilities"]:
        capability["input_json_schema"], capability["output_json_schema"] = roots[n : n + 2]
        n += 2
    system["schema_fragments"] = dict(zip(system["schema_fragments"], roots[n:], strict=True))


def _references(system: dict[str, Any]) -> list[dict[str, Any]]:
    values = [
        system.get("position_reference"),
        *(c.get("reference") for c in system["capabilities"]),
    ]
    if any(not isinstance(value, dict) for value in values):
        raise ValueError("Complete versioned context references are required")
    return cast(list[dict[str, Any]], values)


def _share_references(system: dict[str, Any]) -> None:
    if "reference_defaults" in system or "reference_expansion" in system:
        raise ValueError("Reference defaults are reserved for the encoded context")
    refs = _references(system)
    for ref in refs:
        if tuple(ref) != _REF_FIELDS or _bytes(ref) != _bytes(
            AssetVersionContract.model_validate(ref).model_dump(mode="json")
        ):
            raise ValueError("Reference is not its complete canonical versioned value")
    defaults = {
        key: refs[0][key]
        for key in ("scope", "schema_version")
        if all(ref[key] == refs[0][key] for ref in refs)
    }
    if not defaults:
        return
    before = copy.deepcopy(system)
    for ref in refs:
        for key in defaults:
            del ref[key]
    system["reference_defaults"] = defaults
    system["reference_expansion"] = _REF_EXPAND

    def wire(value: object) -> int:
        return len(_bytes(_bytes(value).decode()))

    if wire(system) >= wire(before):
        system.clear()
        system.update(before)


def _expand_references(system: dict[str, Any]) -> None:
    if "reference_defaults" not in system and "reference_expansion" not in system:
        return
    defaults = system.get("reference_defaults")
    if (
        not isinstance(defaults, dict)
        or not defaults
        or set(defaults) - {"scope", "schema_version"}
        or system.get("reference_expansion") != _REF_EXPAND
    ):
        raise ValueError("Unknown reference defaults or expansion")
    for ref in _references(system):
        if set(ref) & defaults.keys() or set(ref) | defaults.keys() != set(_REF_FIELDS):
            raise ValueError("Ambiguous or incomplete context reference")
        expanded = {key: defaults[key] if key in defaults else ref[key] for key in _REF_FIELDS}
        if _bytes(expanded) != _bytes(
            AssetVersionContract.model_validate(expanded).model_dump(mode="json")
        ):
            raise ValueError("Decoded reference is not its exact canonical version")
        ref.clear()
        ref.update(expanded)
    del system["reference_defaults"]
    del system["reference_expansion"]


def ordered_schema_context(system_v3: Mapping[str, Any]) -> dict[str, Any]:
    system = _copy(dict(system_v3))
    if "schema_node_encoding" in system or "schema_vocabulary" in system:
        raise ValueError("Ordered nodes require an unencoded v3 schema context")
    validate_fragment_context(system)
    keys: list[str] = []
    refs: list[str] = []

    def encode(node: Any) -> Any:
        if isinstance(node, bool):
            return node
        if not isinstance(node, dict):
            raise ValueError("Schema positions require object or boolean schemas")
        codes, values = "", []
        for key, value in node.items():
            if key not in keys:
                keys.append(key)
            index = keys.index(key)
            if index >= len(_SYMBOLS):
                raise ValueError("Schema key inventory exceeds fixed bounded encoding")
            codes += _SYMBOLS[index]
            if key == "type":
                if isinstance(value, str) and value in _TYPES:
                    value = _TYPES.index(value)
                elif isinstance(value, list) and all(
                    isinstance(v, str) and v in _TYPES for v in value
                ):
                    value = [_TYPES.index(v) for v in value]
                else:
                    raise ValueError("Unknown schema type")
            elif key == "$ref":
                if not isinstance(value, str):
                    raise ValueError("Schema reference must be a string")
                if value not in refs:
                    refs.append(value)
                value = refs.index(value)
            elif key in _MAPS and isinstance(value, dict):
                value = {name: encode(child) for name, child in value.items()}
            elif isinstance(value, list) and (key in _ARRAYS or key == "items"):
                value = [encode(child) for child in value]
            elif key in _SINGLE and isinstance(value, (dict, bool)):
                value = encode(value)
            else:
                value = copy.deepcopy(value)
            values.append(value)
        return [codes, *values]

    _replace_roots(system, [encode(root) for root in _roots(system)])
    system["profile"] = MODEL_CONTEXT_V5
    system["schema_node_encoding"] = {
        "profile": _PROFILE,
        "keys": keys,
        "types": list(_TYPES),
        "refs": refs,
        "decode": _DECODE,
    }
    _share_references(system)
    return _copy(system)


def expand_ordered_schema_context(system_v5: Mapping[str, Any]) -> dict[str, Any]:
    system = _copy(dict(system_v5))
    original = _bytes(system)
    metadata = system.get("schema_node_encoding")
    if system.get("profile") != MODEL_CONTEXT_V5 or not isinstance(metadata, dict):
        raise ValueError("Unknown ordered schema context")
    keys, refs = metadata.get("keys"), metadata.get("refs")
    if (
        not isinstance(keys, list)
        or not keys
        or len(keys) > len(_SYMBOLS)
        or any(not isinstance(k, str) for k in keys)
        or len(set(keys)) != len(keys)
    ):
        raise ValueError("Unknown schema key inventory")
    if (
        not isinstance(refs, list)
        or any(not isinstance(r, str) for r in refs)
        or len(set(refs)) != len(refs)
    ):
        raise ValueError("Unknown schema reference inventory")

    def decode(node: Any) -> Any:
        if isinstance(node, bool):
            return node
        if (
            not isinstance(node, list)
            or not node
            or not isinstance(node[0], str)
            or len(node[0]) != len(node) - 1
            or len(set(node[0])) != len(node[0])
        ):
            raise ValueError("Malformed ordered schema node")
        result = {}
        for code, value in zip(node[0], node[1:], strict=True):
            index = _SYMBOLS.find(code)
            if not 0 <= index < len(keys):
                raise ValueError("Unknown schema key code")
            key = keys[index]
            if key == "type":

                def schema_type(v: Any) -> str:
                    if type(v) is not int or not 0 <= v < len(_TYPES):
                        raise ValueError("Unknown schema type code")
                    return _TYPES[v]

                value = (
                    [schema_type(v) for v in value]
                    if isinstance(value, list)
                    else schema_type(value)
                )
            elif key == "$ref":
                if type(value) is not int or not 0 <= value < len(refs):
                    raise ValueError("Unknown schema reference code")
                value = refs[value]
            elif key in _MAPS and isinstance(value, dict):
                value = {name: decode(child) for name, child in value.items()}
            elif isinstance(value, list) and (
                key in _ARRAYS or (key == "items" and not (value and isinstance(value[0], str)))
            ):
                value = [decode(child) for child in value]
            elif key in _SINGLE and isinstance(value, (list, bool)):
                value = decode(value)
            else:
                value = copy.deepcopy(value)
            result[key] = value
        return result

    _replace_roots(system, [decode(root) for root in _roots(system)])
    del system["schema_node_encoding"]
    _expand_references(system)
    system["profile"] = "gridcrew.model.acceptance-context.v3"
    validate_fragment_context(system)
    if _bytes(ordered_schema_context(system)) != original:
        raise ValueError("Ordered schema context is not its exact canonical encoding")
    return system
