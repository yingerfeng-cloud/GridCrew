"""Explicit V3 JSON wire syntax, preserving model-authored argument values.

Objects use member arrays to keep the recursive provider schema closed. This is
decoding a versioned representation, never repairing or completing a proposal.
"""

from __future__ import annotations

import copy
import json
import math
from typing import Any, cast

from gridcrew_contracts.acceptance_decisions import AcceptanceAgentDecisionV3
from gridcrew_contracts.json_values import JsonShapeError, decode_json

ALIASES = {
    "tenant_id": "@t",
    "organization_id": "@o",
    "workspace_id": "@w",
    "object_id": "@i",
    "schema_version": "@v",
    "arguments_json": "args",
}
NOTE = (
    "args=[{k:name,j:value}]; objects={m:[{k,j}]}; "
    "@t/@o/@w/@i/@v=tenant/org/workspace/object_id/schema_version."
)


def _metadata(value: Any, *, expand: bool) -> Any:
    if isinstance(value, list):
        return [_metadata(item, expand=expand) for item in value]
    if not isinstance(value, dict):
        return value
    mapping = {v: k for k, v in ALIASES.items()} if expand else ALIASES
    forbidden = ALIASES if expand else mapping.values()
    if any(key in forbidden for key in value):
        raise JsonShapeError("wire_metadata_form")
    result = {}
    for key, item in value.items():
        # Argument member names and values are business data, not metadata.
        result[mapping.get(key, key)] = (
            copy.deepcopy(item)
            if key == ("args" if expand else "arguments_json")
            else _metadata(item, expand=expand)
        )
    return result


def _value(value: Any, budget: list[int], depth: int) -> Any:
    budget[0] -= 1
    if budget[0] < 0 or depth > 32:
        raise JsonShapeError("wire_argument_bound")
    if isinstance(value, dict):
        if set(value) != {"m"}:
            raise JsonShapeError("wire_object_form")
        return _members(value["m"], budget, depth + 1)
    if isinstance(value, list):
        return [_value(item, budget, depth + 1) for item in value]
    if value is None or type(value) in (str, int, bool):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise JsonShapeError("wire_json_value")


def _members(value: Any, budget: list[int], depth: int = 0) -> dict[str, Any]:
    if not isinstance(value, list) or depth > 32:
        raise JsonShapeError("wire_members_required")
    result = {}
    for entry in value:
        budget[0] -= 1
        if (
            budget[0] < 0
            or not isinstance(entry, dict)
            or set(entry) != {"k", "j"}
            or not isinstance(entry["k"], str)
            or entry["k"] in result
        ):
            raise JsonShapeError("wire_member_invalid_or_duplicate")
        result[entry["k"]] = _value(entry["j"], budget, depth + 1)
    return result


def decode_decision(value: Any) -> dict[str, Any]:
    """Expand only explicit V3 fields; absent arguments are never defaulted."""
    result = _metadata(value, expand=True)
    if not isinstance(result, dict) or result.get("schema_version") != 3:
        raise JsonShapeError("wire_version")
    plan = result.get("plan")
    if not isinstance(plan, list) or len(plan) > 8:
        raise JsonShapeError("wire_plan")
    for step in plan:
        if not isinstance(step, dict) or "arguments_json" not in step:
            raise JsonShapeError("wire_arguments_required")
        arguments = _members(step["arguments_json"], [8192])
        encoded = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        # Preserve all original per-argument byte/depth/node bounds.
        decode_json(encoded, max_bytes=16384)
        step["arguments_json"] = encoded
    return result


def _encode_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {"m": [{"k": k, "j": _encode_value(v)} for k, v in value.items()]}
    if isinstance(value, list):
        return [_encode_value(item) for item in value]
    return value


def encode_decision(value: AcceptanceAgentDecisionV3) -> dict[str, Any]:
    """Lossless inverse for explicit V3 producers, not a model-response repair."""
    result = value.model_dump(mode="json")
    for step in result["plan"]:
        arguments = decode_json(step["arguments_json"], max_bytes=16384)
        assert isinstance(arguments, dict)  # Already validated by AgentPlanStep.
        step["arguments_json"] = [{"k": k, "j": _encode_value(v)} for k, v in arguments.items()]
    return cast(dict[str, Any], _metadata(result, expand=False))


def argument_schema(schema: dict[str, Any], *, aliases: bool = True) -> dict[str, Any]:
    """Replace only arguments and technical field names; retain every other bound."""
    value = copy.deepcopy(schema)
    definitions = value["$defs"]
    if {"Jv", "Jm"} & definitions.keys():
        raise ValueError("wire_schema_definition_collision")
    definitions["Jm"] = {
        "type": "object",
        "properties": {"k": {"type": "string"}, "j": {"$ref": "#/$defs/Jv"}},
        "required": ["k", "j"],
        "additionalProperties": False,
    }
    definitions["Jv"] = {
        "anyOf": [
            {"type": "null"},
            {"type": "boolean"},
            {"type": "number"},
            {"type": "string"},
            {"type": "array", "items": {"$ref": "#/$defs/Jv"}},
            {
                "type": "object",
                "properties": {"m": {"type": "array", "items": {"$ref": "#/$defs/Jm"}}},
                "required": ["m"],
                "additionalProperties": False,
            },
        ]
    }
    step = value["properties"]["plan"]["items"]
    while "$ref" in step:
        step = definitions[step["$ref"].removeprefix("#/$defs/")]
    step["properties"]["arguments_json"] = {"type": "array", "items": {"$ref": "#/$defs/Jm"}}
    # V3 requires an explicit argument array, including an empty one.
    step["required"] = list(dict.fromkeys([*step.get("required", []), "arguments_json"]))
    if aliases:
        alias_schema(value)
    return value


def alias_schema(value: dict[str, Any]) -> None:
    """Visit schema positions only; enum, pattern and business literals stay exact."""
    for key in ("$defs", "properties", "patternProperties", "dependentSchemas"):
        children = value.get(key)
        if isinstance(children, dict):
            for child in children.values():
                if isinstance(child, dict):
                    alias_schema(child)
            if key == "properties":
                value[key] = {ALIASES.get(k, k): v for k, v in children.items()}
    if isinstance(value.get("required"), list):
        value["required"] = [ALIASES.get(k, k) for k in value["required"]]
    for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
        for child in value.get(key, []):
            if isinstance(child, dict):
                alias_schema(child)
    for key in ("items", "additionalProperties", "not", "if", "then", "else"):
        if isinstance(value.get(key), dict):
            alias_schema(value[key])


def wire_schema() -> dict[str, Any]:
    return argument_schema(AcceptanceAgentDecisionV3.model_json_schema())
