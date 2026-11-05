"""Governance v7 provider schema restrictions from the existing composed catalog.

These constraints grant no authority and never rewrite a provider response.
The ordinary server validator still checks the complete proposal and permissions.
"""

from __future__ import annotations

import copy
import json
from typing import Any, cast

from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.json_values import decode_json


def _definition(schema: dict[str, Any], reference: dict[str, Any]) -> dict[str, Any]:
    path = reference.get("$ref")
    if not isinstance(path, str) or not path.startswith("#/$defs/"):
        raise ValueError("native_catalog_schema_reference_invalid")
    return cast(dict[str, Any], schema["$defs"][path.removeprefix("#/$defs/")])


def _pinned_object(value: dict[str, Any]) -> dict[str, Any]:
    properties = {}
    for name, item in value.items():
        if isinstance(item, dict):
            properties[name] = _pinned_object(item)
        elif item is None:
            properties[name] = {"type": "null"}
        elif type(item) is int:
            properties[name] = {"type": "integer", "enum": [item]}
        elif isinstance(item, str):
            properties[name] = {"type": "string", "enum": [item]}
        else:
            raise ValueError("native_catalog_reference_value_invalid")
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _input_fields(node: Any, system: dict[str, Any], depth: int = 0) -> tuple[str, ...]:
    if depth > 30 or not isinstance(node, list) or not node or not isinstance(node[0], str):
        raise ValueError("native_catalog_input_schema_invalid")
    symbols = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-_"
    keys = system["schema_node_encoding"]["keys"]
    if len(node) != len(node[0]) + 1:
        raise ValueError("native_catalog_input_schema_invalid")
    decoded = {
        keys[symbols.index(code)]: value for code, value in zip(node[0], node[1:], strict=True)
    }
    if "$s" in decoded:
        if len(decoded) != 1:
            raise ValueError("native_catalog_input_fragment_invalid")
        return _input_fields(system["schema_fragments"][decoded["$s"]], system, depth + 1)
    properties = decoded.get("properties")
    if not isinstance(properties, dict) or not properties or len(properties) > 32:
        raise ValueError("native_catalog_input_fields_required")
    return tuple(properties)


def constrain_catalog(schema: dict[str, Any], system: dict[str, Any]) -> dict[str, Any]:
    """Keep every original field; narrow references and missing-input choices only."""
    value = copy.deepcopy(schema)
    defaults = system.get("reference_defaults", {})
    if not isinstance(defaults, dict) or set(defaults) - {"scope", "schema_version"}:
        raise ValueError("native_catalog_reference_defaults_invalid")

    def reference(raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict) or set(raw) & defaults.keys():
            raise ValueError("native_catalog_reference_invalid")
        return AssetVersionContract.model_validate({**defaults, **raw}).model_dump(mode="json")

    position = reference(system["position_reference"])
    capabilities = system["capabilities"]
    if (
        position["kind"] != "position"
        or not isinstance(capabilities, list)
        or not 1 <= len(capabilities) <= 32
    ):
        raise ValueError("native_catalog_bounded_capabilities_required")
    if any(
        reference(capability["reference"])["kind"] not in {"skill", "tool"}
        for capability in capabilities
    ):
        raise ValueError("native_catalog_capability_kind_invalid")

    position_schema = _definition(value, value["properties"]["position_reference"])
    position_schema.clear()
    position_schema.update(_pinned_object(position))
    identity_schema = _definition(value, value["properties"]["identity"])
    for field in ("input_revision", "run_generation"):
        number = system["decision_identity"][field]
        if type(number) is not int or number < 1:
            raise ValueError("native_catalog_identity_generation_invalid")
        identity_schema["properties"][field] = {"type": "integer", "enum": [number]}
    missing = _definition(value, value["properties"]["missing_inputs"]["items"])
    fields: set[str] = set()
    for capability in capabilities:
        fields.update(_input_fields(capability["input_json_schema"], system))
    # The existing server validator still enforces the exact step/checksum/field
    # association. The provider schema only eliminates unknown catalog values.
    missing["properties"]["parameter"] = {"type": "string", "enum": sorted(fields)}
    return value


def constrain_source_inputs(
    schema: dict[str, Any],
    request: ModelCallRequest,
    messages: list[dict[str, str]],
    *,
    constrain_citations: bool = False,
) -> dict[str, Any]:
    """V15 generation hints exclude source-field reads the server would always reject.

    Only the already composed source header supplies media type. Content/facts do
    not change the header, and every header reference must be in this request.
    The original semantic checker remains the authority over returned proposals.
    """
    user = next((row for row in messages if row.get("role") == "user"), None)
    payload = decode_json(user["content"]) if user is not None else None
    sources = payload.get("sources") if isinstance(payload, dict) else None
    if not isinstance(sources, list):
        raise ValueError("native_source_headers_required")

    def key(reference: object) -> str:
        return json.dumps(reference, sort_keys=True, separators=(",", ":"), allow_nan=False)

    references = {
        key(ref.model_dump(mode="json")): ref.model_dump(mode="json")
        for ref in request.input_references
    }
    excluded: set[str] = set()
    for source in sources:
        if not isinstance(source, dict) or not isinstance(source.get("media_type"), str):
            raise ValueError("native_source_header_invalid")
        source_key = key(source.get("artifact"))
        if source_key not in references:
            raise ValueError("native_source_reference_not_requested")
        if source["media_type"] != "application/json":
            excluded.add(source_key)
    allowed = [ref for source_key, ref in references.items() if source_key not in excluded]
    value = copy.deepcopy(schema)

    def resolve(node: dict[str, Any]) -> dict[str, Any]:
        for _ in range(32):
            if "$ref" not in node:
                return node
            node = _definition(value, node)
        raise ValueError("native_source_schema_reference_cycle")

    plan = resolve(resolve(value["properties"]["plan"])["items"])
    reference = resolve(resolve(plan["properties"]["input_references"])["items"])
    choice = resolve(reference["properties"]["value"])

    def narrow_sources(choice: dict[str, Any], kind: str) -> None:
        branches = choice["anyOf"]
        source_branches = [
            branch
            for branch in branches
            if resolve(resolve(branch)["properties"]["kind"]).get("enum") == [kind]
        ]
        if len(source_branches) != 1:
            raise ValueError("native_source_schema_branch_invalid")
        branch = source_branches[0]
        if allowed:
            resolve(branch)["properties"]["source"] = (
                _pinned_object(allowed[0])
                if len(allowed) == 1
                else {"anyOf": [_pinned_object(ref) for ref in allowed]}
            )
        else:
            choice["anyOf"] = [item for item in branches if item is not branch]

    narrow_sources(choice, "source_field")
    if constrain_citations:
        # V16 covers evidence citations as well as parameter reads. V15 keeps
        # its original provider bytes for historical input reconstruction.
        citations = resolve(resolve(value["properties"]["evidence_references"])["items"])
        narrow_sources(citations, "json_field")
    return value
