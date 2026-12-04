"""Versioned strict output projection for owned M3 messages, never an authority.

Legacy messages retain their exact wire bytes. Only an explicit server-composed
mode selects this codec. Capability schemas and business values retain their
exact meaning; the same output validators and Tool Gateway still apply.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter
from collections.abc import Callable
from functools import lru_cache
from typing import Any, cast

from gridcrew_contracts.acceptance_decisions import (
    AcceptanceAgentDecisionV2,
    AcceptanceAgentDecisionV3,
)
from gridcrew_contracts.acceptance_wire_v3 import NOTE, argument_schema, wire_schema
from gridcrew_contracts.agent_decisions import AgentDecisionIdentity
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_targets import ModelTargetDescriptor

NATIVE_OUTPUT_MARKER = "_gridcrew_output_mode"
NATIVE_OUTPUT_MODE = "protocol_native_v1"
NATIVE_ARGUMENT_KEYS_MODE = "protocol_native_v2"

SYMBOLS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-_"
MAPS = {"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"}
ARRAYS = {"allOf", "anyOf", "oneOf", "prefixItems"}
SINGLES = {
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
DECODE = (
    "Schema=[codes,values...]; codes use 0-9A-Za-z-_ to index keys; type/$ref index "
    "types/refs. null slots are unused. Keep literal names/values; recursively expand "
    "sole $s from schema_fragments, then resolve JSON Schema $ref."
)


def project_context(original: dict[str, Any]) -> dict[str, Any]:
    if original.get("profile") not in {
        "gridcrew.model.acceptance-context.v5",
        "gridcrew.model.acceptance-context.v6",
    }:
        raise ValueError("native_output_requires_exact_ordered_context")
    metadata = original.get("schema_node_encoding")
    pool = original.get("schema_fragments")
    capabilities = original.get("capabilities")
    if (
        not isinstance(metadata, dict)
        or not isinstance(pool, dict)
        or not isinstance(capabilities, list)
    ):
        raise ValueError("native_output_requires_complete_schema_context")
    keys, refs, types = metadata.get("keys"), metadata.get("refs"), metadata.get("types")
    if (
        metadata.get("profile") != "gridcrew.json-schema.ordered-nodes.v1"
        or not isinstance(keys, list)
        or not 1 <= len(keys) <= len(SYMBOLS)
        or any(not isinstance(key, str) for key in keys)
        or len(keys) != len(set(keys))
        or not isinstance(refs, list)
        or any(not isinstance(ref, str) for ref in refs)
        or types != ["null", "boolean", "object", "array", "number", "integer", "string"]
        or len(pool) > 30
        or len(capabilities) > 32
    ):
        raise ValueError("native_output_schema_metadata_invalid")
    used_keys: set[int] = set()
    used_refs: set[int] = set()
    needed: set[str] = set()
    count = 0

    def walk(node: Any, ancestry: tuple[str, ...] = (), depth: int = 0) -> None:
        nonlocal count
        count += 1
        if count > 8192 or depth > 32:
            raise ValueError("native_output_schema_graph_bound")
        if isinstance(node, bool):
            return
        if (
            not isinstance(node, list)
            or not node
            or not isinstance(node[0], str)
            or len(node) != len(node[0]) + 1
            or len(set(node[0])) != len(node[0])
        ):
            raise ValueError("native_output_schema_node_invalid")
        for code, value in zip(node[0], node[1:], strict=True):
            index = SYMBOLS.find(code)
            if not 0 <= index < len(keys):
                raise ValueError("native_output_schema_key_invalid")
            used_keys.add(index)
            key = keys[index]
            if key == "$s":
                if (
                    node[0] != code
                    or not isinstance(value, str)
                    or value not in pool
                    or value in ancestry
                ):
                    raise ValueError("native_output_schema_fragment_invalid")
                if value not in needed:
                    walk(pool[value], (*ancestry, value), depth + 1)
                    needed.add(value)
            elif key == "$ref":
                if type(value) is not int or not 0 <= value < len(refs):
                    raise ValueError("native_output_schema_ref_invalid")
                used_refs.add(value)
            elif key == "type":
                values = value if isinstance(value, list) else [value]
                if not values or any(
                    type(item) is not int or not 0 <= item < len(types) for item in values
                ):
                    raise ValueError("native_output_schema_type_invalid")
            elif key in MAPS and isinstance(value, dict):
                for child in value.values():
                    walk(child, ancestry, depth + 1)
            elif key in ARRAYS and isinstance(value, list):
                for child in value:
                    walk(child, ancestry, depth + 1)
            elif key == "items":
                if isinstance(value, list) and (not value or not isinstance(value[0], str)):
                    for child in value:
                        walk(child, ancestry, depth + 1)
                else:
                    walk(value, ancestry, depth + 1)
            elif key in SINGLES and isinstance(value, (list, bool)):
                walk(value, ancestry, depth + 1)
            # Names/defaults/const/enum/examples are literals, never schema nodes.

    for capability in capabilities:
        if not isinstance(capability, dict):
            raise ValueError("native_output_capability_invalid")
        walk(capability["input_json_schema"])
        walk(capability["output_json_schema"])
    result = copy.deepcopy(original)
    result["profile"] = "gridcrew.model.protocol-native-context.v1"
    result.pop("output_json_schema")
    result.pop("schema_encoding")
    result["schema_fragments"] = {key: copy.deepcopy(pool[key]) for key in pool if key in needed}
    result["schema_node_encoding"] = {
        "profile": "gridcrew.json-schema.ordered-nodes.v2",
        "keys": [key if index in used_keys else None for index, key in enumerate(keys)],
        "types": list(types),
        "refs": [ref if index in used_refs else None for index, ref in enumerate(refs)],
        "decode": DECODE,
    }
    return result


_SCHEMA_MAPS = ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas")
_SCHEMA_LISTS = ("allOf", "anyOf", "oneOf", "prefixItems")
_SCHEMA_SINGLES = (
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
)


def _schema_map(node: Any, visit: Callable[[dict[str, Any]], dict[str, Any] | None]) -> Any:
    if not isinstance(node, dict):
        return copy.deepcopy(node)
    changed = visit(node)
    if changed is not None:
        return changed
    # Copy each schema subtree through its recursive visit, rather than copying
    # the complete subtree here and then replacing every visited child again.
    # Literal values still receive a deep copy and retain their original order.
    result: dict[str, Any] = {}
    for key, value in node.items():
        nested = (isinstance(value, dict) and (key in _SCHEMA_MAPS or key in _SCHEMA_SINGLES)) or (
            key in _SCHEMA_LISTS and isinstance(value, list)
        )
        result[key] = None if nested else copy.deepcopy(value)
    # Preserve visitor order too: factoring uses it to break equal-cost ties.
    for key in _SCHEMA_MAPS:
        if isinstance(node.get(key), dict):
            result[key] = {name: _schema_map(child, visit) for name, child in node[key].items()}
    for key in _SCHEMA_LISTS:
        if isinstance(node.get(key), list):
            result[key] = [_schema_map(child, visit) for child in node[key]]
    for key in _SCHEMA_SINGLES:
        if isinstance(node.get(key), dict):
            result[key] = _schema_map(node[key], visit)
    return result


def native_schema(node: dict[str, Any]) -> dict[str, Any]:
    def convert(schema: dict[str, Any]) -> dict[str, Any]:
        value = {
            key: copy.deepcopy(child)
            for key, child in schema.items()
            if key not in {"title", "description", "default", "discriminator"}
        }
        if "oneOf" in value:
            discriminator = schema.get("discriminator")
            if not isinstance(discriminator, dict) or discriminator.get("propertyName") != "kind":
                raise ValueError("unsupported_native_union")
            alternatives = value.pop("oneOf")
            mapping = discriminator.get("mapping", {})
            if len(mapping) != len(alternatives) or {
                branch.get("$ref") for branch in alternatives
            } != set(mapping.values()):
                raise ValueError("ambiguous_native_union")
            value["anyOf"] = alternatives
        if "const" in value:
            value["enum"] = [value.pop("const")]
        if value.get("type") == "object":
            if value.get("additionalProperties") is not False:
                raise ValueError("native_object_not_closed")
            value["required"] = list(value.get("properties", {}))
        return value

    # Walk schema positions after applying each local normalization; literal
    # property names, const/default/example data are never schema keywords.
    def walk(value: Any) -> Any:
        if not isinstance(value, dict):
            return copy.deepcopy(value)
        result = convert(value)
        for key in _SCHEMA_MAPS:
            if isinstance(result.get(key), dict):
                result[key] = {name: walk(child) for name, child in result[key].items()}
        for key in _SCHEMA_LISTS:
            if isinstance(result.get(key), list):
                result[key] = [walk(child) for child in result[key]]
        for key in _SCHEMA_SINGLES:
            if isinstance(result.get(key), dict):
                result[key] = walk(result[key])
        return result

    return cast(dict[str, Any], walk(node))


def kind_constrained_schema(*, native_arguments: bool = False) -> dict[str, Any]:
    schema = (
        AcceptanceAgentDecisionV3 if native_arguments else AcceptanceAgentDecisionV2
    ).model_json_schema()
    definitions = schema["$defs"]
    base = definitions["AssetVersionContract"]
    for name, kinds in (
        ("PositionReference", ["position"]),
        ("SkillReference", ["skill"]),
        ("CapabilityReference", ["skill", "tool"]),
    ):
        node = copy.deepcopy(base)
        node["properties"]["kind"] = {"type": "string", "enum": kinds}
        definitions[name] = node
    schema["properties"]["position_reference"] = {"$ref": "#/$defs/PositionReference"}
    schema["properties"]["selected_skill"] = {
        "anyOf": [{"$ref": "#/$defs/SkillReference"}, {"type": "null"}]
    }
    definitions["AgentPlanStep"]["properties"]["capability"] = {
        "$ref": "#/$defs/CapabilityReference"
    }
    del definitions["AssetVersionContract"]
    return schema


def factor_native(schema: dict[str, Any]) -> dict[str, Any]:
    original = raw(schema)
    if len(original) > 65536:
        return _factor_native(schema)
    # Cache only this pure transformation, keyed by complete ordered JSON bytes.
    # Fresh objects prevent callers from changing another request's schema; all
    # identity, scope and contract checks still run before using the result.
    return cast(dict[str, Any], json.loads(_factor_native_bytes(original)))


@lru_cache(maxsize=32)
def _factor_native_bytes(original: bytes) -> bytes:
    return raw(_factor_native(json.loads(original)))


def _factor_native(schema: dict[str, Any]) -> dict[str, Any]:
    value = copy.deepcopy(schema)
    aliases = {name: chr(65 + i) for i, name in enumerate(value["$defs"])}

    def alias(node: dict[str, Any]) -> dict[str, Any] | None:
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            return {"$ref": "#/$defs/" + aliases[ref[len("#/$defs/") :]]}
        return None

    value = _schema_map(value, alias)
    value["$defs"] = {aliases[name]: node for name, node in value["$defs"].items()}
    for _ in range(20):
        counts: Counter[bytes] = Counter()

        def count(node: dict[str, Any], counts: Counter[bytes] = counts) -> None:
            if "$ref" not in node and "type" in node:
                counts[raw(node)] += 1

        _schema_map(value, count)
        before = len(raw(value))
        best: tuple[int, dict[str, Any]] | None = None
        for key, number in counts.items():
            if number < 2:
                continue
            name = next(
                chr(i) for i in range(65, 123) if chr(i).isalpha() and chr(i) not in value["$defs"]
            )

            def replace(
                node: dict[str, Any], name: str = name, key: bytes = key
            ) -> dict[str, Any] | None:
                return {"$ref": "#/$defs/" + name} if raw(node) == key else None

            candidate = cast(dict[str, Any], _schema_map(value, replace))
            candidate["$defs"][name] = json.loads(key)
            cost = len(raw(candidate))
            if cost < before and (best is None or cost < best[0]):
                best = (cost, candidate)
        if best is None:
            break
        value = best[1]
    return value


def raw(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


@lru_cache(maxsize=2)
def schema_bytes(*, native_arguments: bool = False) -> bytes:
    return raw(
        factor_native(native_schema(kind_constrained_schema(native_arguments=native_arguments)))
    )


@lru_cache(maxsize=1)
def contract_checksum() -> str:
    original = json.dumps(
        AcceptanceAgentDecisionV2.model_json_schema(),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    ).encode()
    return hashlib.sha256(original).hexdigest()


@lru_cache(maxsize=1)
def native_argument_contract_checksum() -> str:
    return hashlib.sha256(
        json.dumps(
            wire_schema(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()


def response_format(request: ModelCallRequest, system: dict[str, Any]) -> dict[str, Any]:
    reference = request.output_contract
    native_arguments = (reference.schema_key, reference.schema_version, reference.checksum) == (
        "gridcrew.agent.acceptance-decision.v3",
        3,
        native_argument_contract_checksum(),
    )
    if not native_arguments and (
        reference.schema_key,
        reference.schema_version,
        reference.checksum,
    ) != ("gridcrew.agent.acceptance-decision.v2", 2, contract_checksum()):
        raise ValueError("native_output_contract_mismatch")
    c = request.context
    expected = AgentDecisionIdentity(
        context_checksum=hashlib.sha256(
            json.dumps(
                c.model_dump(mode="json"),
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
                allow_nan=False,
            ).encode()
        ).hexdigest(),
        release_checksum=c.release.checksum,
        input_digest=c.input_digest,
        input_revision=c.input_revision,
        run_generation=c.run_generation,
    )
    if AgentDecisionIdentity.model_validate(system.get("decision_identity")) != expected:
        raise ValueError("native_output_identity_mismatch")
    schema = json.loads(schema_bytes(native_arguments=native_arguments))
    identity = schema["$defs"][schema["properties"]["identity"]["$ref"].removeprefix("#/$defs/")]
    for field in ("context_checksum", "release_checksum", "input_digest"):
        identity["properties"][field] = {"type": "string", "enum": [getattr(expected, field)]}
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "gc_decision_v3" if native_arguments else "gc_decision",
            "strict": True,
            "schema": schema,
        },
    }


def _shared_scope(schema: dict[str, Any], system: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Carry shared reference constants in the strict schema once, without losing them."""
    from gridcrew_model_gateway.native_catalog import _definition, _pinned_object

    defaults = system.get("reference_defaults", {})
    if set(defaults) != {"scope", "schema_version"}:
        return schema, False
    value = copy.deepcopy(schema)
    selected = _definition(value, value["properties"]["selected_skill"]["anyOf"][0])
    plan = _definition(value, value["properties"]["plan"]["items"])
    capability = _definition(value, plan["properties"]["capability"])
    for node in (selected, capability):
        node["properties"]["scope"] = _pinned_object(defaults["scope"])
        node["properties"]["schema_version"] = {
            "type": "integer",
            "enum": [defaults["schema_version"]],
        }
    value = factor_native(value)
    definitions = value["$defs"]
    seen: set[str] = set()
    pending: list[str] = []

    def visit(node: dict[str, Any]) -> None:
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            name = ref.removeprefix("#/$defs/")
            if name not in seen:
                if name not in definitions:
                    raise ValueError("native_context_unresolved_output_reference")
                seen.add(name)
                pending.append(name)

    _schema_map({key: child for key, child in value.items() if key != "$defs"}, visit)
    while pending:
        _schema_map(definitions[pending.pop()], visit)
    value["$defs"] = {name: child for name, child in definitions.items() if name in seen}
    return value, True


ARK_CONSTRAINT_NOTE = "Bounds: "
_ARK_CONSTRAINT_CODES = {
    "minLength": "l",
    "maxLength": "L",
    "minItems": "i",
    "maxItems": "I",
    "minimum": "n",
    "maximum": "N",
    "pattern": "p",
    "format": "f",
    "minProperties": "o",
    "maxProperties": "O",
    "exclusiveMinimum": "e",
    "exclusiveMaximum": "E",
    "multipleOf": "m",
}
_ARK_SCHEMA_KEYS = {
    "type",
    "$ref",
    "$defs",
    "definitions",
    "const",
    "enum",
    "anyOf",
    "oneOf",
    "allOf",
    "prefixItems",
    "items",
    "unevaluatedItems",
    "properties",
    "required",
    "additionalProperties",
    "unevaluatedProperties",
    "description",
    "$comment",
}


def ark_response_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Use Ark's documented structural subset; retain other server checks as annotations.

    The complete backend contract remains authoritative. Annotation data is
    lossless, and property/enum business literals are never treated as schemas.
    """

    used: set[str] = set()

    def walk(node: Any) -> Any:
        if not isinstance(node, dict):
            return copy.deepcopy(node)
        value = copy.deepcopy(node)
        if "description" in value or "$comment" in value:
            raise ValueError("ark_schema_annotation_collision")
        unsupported = {key: value.pop(key) for key in tuple(value) if key not in _ARK_SCHEMA_KEYS}
        if unsupported:
            if unsupported.keys() - _ARK_CONSTRAINT_CODES.keys():
                raise ValueError("ark_schema_unsupported_server_constraint")
            used.update(unsupported)
            # JSON values remain exact, including commas/quotes in patterns.
            # The root legend gives each code's original JSON Schema keyword.
            value["$comment"] = ",".join(
                _ARK_CONSTRAINT_CODES[key] + raw(item).decode() for key, item in unsupported.items()
            )
        reference = value.get("$ref")
        if isinstance(reference, str) and not reference.startswith("#/"):
            raise ValueError("ark_schema_local_references_required")
        for key in _SCHEMA_MAPS:
            if isinstance(value.get(key), dict):
                value[key] = {name: walk(child) for name, child in value[key].items()}
        for key in _SCHEMA_LISTS:
            if isinstance(value.get(key), list):
                value[key] = [walk(child) for child in value[key]]
        for key in _SCHEMA_SINGLES:
            if isinstance(value.get(key), dict):
                value[key] = walk(value[key])
        return value

    result = cast(dict[str, Any], walk(schema))
    if used:
        result["description"] = ARK_CONSTRAINT_NOTE + ",".join(
            code + "=" + key for key, code in _ARK_CONSTRAINT_CODES.items() if key in used
        )
    return result


def encode_native_output(
    request: ModelCallRequest,
    target: ModelTargetDescriptor,
    messages: list[dict[str, str]],
) -> tuple[list[dict[str, str]], dict[str, Any]] | None:
    """Project only explicitly selected owned frames; no network or key access."""
    try:
        system = decode_json(messages[0]["content"], max_bytes=65536)
    except ValueError:
        return None  # Legacy system instructions may be plain text.
    if not isinstance(system, dict) or NATIVE_OUTPUT_MARKER not in system:
        return None
    mode = system.pop(NATIVE_OUTPUT_MARKER)
    if mode not in {NATIVE_OUTPUT_MODE, NATIVE_ARGUMENT_KEYS_MODE}:
        raise ValueError("native_output_mode_invalid")
    clean = cast(dict[str, Any], system)
    native_arguments = request.output_contract.schema_key == "gridcrew.agent.acceptance-decision.v3"
    argument_keys = mode == NATIVE_ARGUMENT_KEYS_MODE
    if (clean.get("profile") == "gridcrew.model.acceptance-context.v6") != argument_keys or (
        argument_keys and not native_arguments
    ):
        raise ValueError("native_argument_keys_context_invalid")
    governance = clean.get("governance")
    profile = governance.get("profile") if isinstance(governance, dict) else None
    # V30 changes pending plan guidance only. Its provider schema is identical to V29.
    if profile == "gridcrew.model.trusted-governance.v30":
        profile = "gridcrew.model.trusted-governance.v29"
    pin_semantics = profile in {
        "gridcrew.model.trusted-governance.v21",
        "gridcrew.model.trusted-governance.v22",
        "gridcrew.model.trusted-governance.v23",
        "gridcrew.model.trusted-governance.v24",
        "gridcrew.model.trusted-governance.v25",
        "gridcrew.model.trusted-governance.v26",
        "gridcrew.model.trusted-governance.v27",
        "gridcrew.model.trusted-governance.v28",
        "gridcrew.model.trusted-governance.v29",
    }
    # V21+ retain V20's projections and the exact server-owned metadata pin.
    schema_profile = "gridcrew.model.trusted-governance.v20" if pin_semantics else profile
    catalog_constraints = isinstance(governance, dict) and schema_profile in {
        "gridcrew.model.trusted-governance.v7",
        "gridcrew.model.trusted-governance.v8",
        "gridcrew.model.trusted-governance.v9",
        "gridcrew.model.trusted-governance.v10",
        "gridcrew.model.trusted-governance.v11",
        "gridcrew.model.trusted-governance.v12",
        "gridcrew.model.trusted-governance.v13",
        "gridcrew.model.trusted-governance.v14",
        "gridcrew.model.trusted-governance.v15",
        "gridcrew.model.trusted-governance.v16",
        "gridcrew.model.trusted-governance.v17",
        "gridcrew.model.trusted-governance.v18",
        "gridcrew.model.trusted-governance.v19",
        "gridcrew.model.trusted-governance.v20",
    }
    compact_metadata = isinstance(governance, dict) and schema_profile in {
        "gridcrew.model.trusted-governance.v9",
        "gridcrew.model.trusted-governance.v10",
        "gridcrew.model.trusted-governance.v11",
        "gridcrew.model.trusted-governance.v12",
        "gridcrew.model.trusted-governance.v13",
        "gridcrew.model.trusted-governance.v14",
        "gridcrew.model.trusted-governance.v15",
        "gridcrew.model.trusted-governance.v16",
        "gridcrew.model.trusted-governance.v17",
        "gridcrew.model.trusted-governance.v18",
        "gridcrew.model.trusted-governance.v19",
        "gridcrew.model.trusted-governance.v20",
    }
    ark_strict = (
        target.target_key == "ark.cn.lite.260915"
        and isinstance(governance, dict)
        and schema_profile
        in {
            "gridcrew.model.trusted-governance.v10",
            "gridcrew.model.trusted-governance.v11",
            "gridcrew.model.trusted-governance.v12",
            "gridcrew.model.trusted-governance.v13",
            "gridcrew.model.trusted-governance.v14",
            "gridcrew.model.trusted-governance.v15",
            "gridcrew.model.trusted-governance.v16",
            "gridcrew.model.trusted-governance.v17",
            "gridcrew.model.trusted-governance.v18",
            "gridcrew.model.trusted-governance.v19",
            "gridcrew.model.trusted-governance.v20",
        }
    )
    bailian_strict = (
        target.target_key == "bailian.cn.qwen38flash.v1"
        and isinstance(governance, dict)
        and schema_profile
        in {
            "gridcrew.model.trusted-governance.v13",
            "gridcrew.model.trusted-governance.v14",
            "gridcrew.model.trusted-governance.v15",
            "gridcrew.model.trusted-governance.v16",
            "gridcrew.model.trusted-governance.v17",
            "gridcrew.model.trusted-governance.v18",
            "gridcrew.model.trusted-governance.v19",
            "gridcrew.model.trusted-governance.v20",
        }
    )
    # Validate the exact compiled output and request identity for either route.
    native = response_format(request, clean)
    if catalog_constraints:
        from gridcrew_model_gateway.native_catalog import constrain_catalog, constrain_source_inputs

        try:
            project_context(clean)
            schema = constrain_catalog(
                native["json_schema"]["schema"], clean, pin_semantics=pin_semantics
            )
            if isinstance(governance, dict) and schema_profile in {
                "gridcrew.model.trusted-governance.v15",
                "gridcrew.model.trusted-governance.v16",
                "gridcrew.model.trusted-governance.v17",
                "gridcrew.model.trusted-governance.v18",
                "gridcrew.model.trusted-governance.v19",
                "gridcrew.model.trusted-governance.v20",
            }:
                schema = constrain_source_inputs(
                    schema,
                    request,
                    messages,
                    constrain_citations=schema_profile
                    in {
                        "gridcrew.model.trusted-governance.v16",
                        "gridcrew.model.trusted-governance.v17",
                        "gridcrew.model.trusted-governance.v18",
                        "gridcrew.model.trusted-governance.v19",
                        "gridcrew.model.trusted-governance.v20",
                    },
                    metadata_aware=schema_profile
                    in {
                        "gridcrew.model.trusted-governance.v18",
                        "gridcrew.model.trusted-governance.v19",
                        "gridcrew.model.trusted-governance.v20",
                    },
                )
            native["json_schema"]["schema"] = factor_native(schema)
        except (KeyError, TypeError, IndexError):
            raise ValueError("native_catalog_context_invalid") from None
    output = copy.deepcopy(messages)
    if (
        target.target_key
        in {
            "openai.global.terra61.v1",
            "openai.global.terra61.none.v1",
            "openai.global.luna6.v1",
            "openai.global.sol61.v1",
        }
        or ark_strict
        or bailian_strict
    ):
        projected = project_context(clean)
        if catalog_constraints:
            if pin_semantics:
                # The exact original checksum is already present in the strict
                # output schema. Do not send a second, independently copied value.
                del projected["semantic_catalog_checksum"]
            # These exact constants are already present in the strict response
            # schema. Keep the role text, capabilities and every business value.
            del projected["position_reference"]
            del projected["decision_identity"]
            # response_format() already verified this exact contract checksum;
            # the complete strict schema is carried in the same provider body.
            del projected["output_contract"]
            skill_pairs = {
                (capability["reference"]["object_id"], capability["reference"]["version"])
                for capability in clean["capabilities"]
                if capability["reference"]["kind"] == "skill"
            }
            options = clean.get("selected_skill_options", [])
            if (
                not isinstance(options, list)
                or len(options) > 32
                or any(
                    not isinstance(pair, list)
                    or len(pair) != 2
                    or not isinstance(pair[0], str)
                    or type(pair[1]) is not int
                    or pair[1] < 1
                    for pair in options
                )
            ):
                raise ValueError("native_catalog_skill_options_invalid")
            if options and skill_pairs == {tuple(pair) for pair in options}:
                del projected["selected_skill_options"]
                del projected["selected_skill_options_encoding"]
            if "reference_expansion" in projected:
                projected["reference_expansion"] = "Apply reference_defaults."
            capabilities = projected["capabilities"]
            columns = list(capabilities[0])
            if all(list(capability) == columns for capability in capabilities):
                # Lossless table encoding removes repeated metadata keys. Each
                # row retains every original schema, reference and business value.
                table = {
                    "columns": columns,
                    "rows": [
                        [capability[column] for column in columns] for capability in capabilities
                    ],
                }
                if len(raw(table)) < len(raw(capabilities)):
                    projected["capabilities"] = table
        if compact_metadata:
            from gridcrew_model_gateway.native_context import compact_context

            native["json_schema"]["schema"], shared = _shared_scope(
                native["json_schema"]["schema"], clean
            )
            if shared:
                del projected["reference_defaults"]
                del projected["reference_expansion"]
            projected = compact_context(projected)
            if argument_keys and any(
                capability.get("binding_id") == "gridcrew.m3.delivery.review.skill.v1"
                for capability in clean["capabilities"]
            ):
                from gridcrew_model_gateway.native_context import compact_review_context

                projected = compact_review_context(projected)
        output[0]["content"] = raw(projected).decode()
        if ark_strict:
            native["json_schema"]["schema"] = ark_response_schema(native["json_schema"]["schema"])
        if native_arguments:
            from gridcrew_model_gateway.native_arguments import (
                compact_single_use_definitions,
                constrain_native_argument_keys,
            )

            # Catalog/source/scope restrictions above use canonical names. Only
            # now project the explicitly negotiated V3 physical representation.
            arguments = argument_schema(native["json_schema"]["schema"])
            if argument_keys:
                arguments = constrain_native_argument_keys(arguments, clean)
            native["json_schema"]["schema"] = compact_single_use_definitions(
                factor_native(arguments)
            )
            projected["wire_args"] = NOTE
            output[0]["content"] = raw(projected).decode()
        if (
            not native_arguments
            and profile
            in {
                "gridcrew.model.trusted-governance.v26",
                "gridcrew.model.trusted-governance.v27",
            }
            and target.target_key
            in {
                "openai.global.terra61.v1",
                "openai.global.terra61.none.v1",
                "openai.global.luna6.v1",
                "openai.global.sol61.v1",
            }
        ):
            from gridcrew_model_gateway.native_arguments import constrain_argument_lexemes

            native["json_schema"]["schema"] = constrain_argument_lexemes(
                native["json_schema"]["schema"],
                portable=profile == "gridcrew.model.trusted-governance.v27",
            )
        if profile in {
            "gridcrew.model.trusted-governance.v25",
            "gridcrew.model.trusted-governance.v26",
            "gridcrew.model.trusted-governance.v27",
            "gridcrew.model.trusted-governance.v28",
            "gridcrew.model.trusted-governance.v29",
        }:
            from gridcrew_model_gateway.native_wire_metadata import compact_wire_metadata

            output = compact_wire_metadata(output)
        return output, native
    if native_arguments:
        # Historical JSON-object providers retain the complete compiled schema
        # in their message context. V3 still requires its exact physical codec
        # and the same server validation; do not silently request V2 strings.
        clean["wire_args"] = NOTE
    if compact_metadata:
        from gridcrew_model_gateway.native_context import capability_table, compact_context

        capability_table(clean)
        clean = compact_context(clean)
    output[0]["content"] = raw(clean).decode()
    if profile in {
        "gridcrew.model.trusted-governance.v25",
        "gridcrew.model.trusted-governance.v26",
        "gridcrew.model.trusted-governance.v27",
        "gridcrew.model.trusted-governance.v28",
        "gridcrew.model.trusted-governance.v29",
    }:
        from gridcrew_model_gateway.native_wire_metadata import compact_wire_metadata

        output = compact_wire_metadata(output)
    return output, {"type": "json_object"}
