"""Versioned schema representations; shared fragments expand to the exact v2 schema."""

import copy
import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from functools import lru_cache
from types import MappingProxyType
from typing import Any, cast

from gridcrew_contracts.json_values import decode_json


def schema_context(schema: dict[str, Any]) -> dict[str, Any]:
    # Traverse schema positions only. A property named title, or title inside a
    # default/example/const value, is application data and must remain intact.
    result = {key: value for key, value in schema.items() if key != "title"}
    for name in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"):
        mapping = result.get(name)
        if isinstance(mapping, dict):
            result[name] = {
                key: schema_context(value) if isinstance(value, dict) else value
                for key, value in mapping.items()
            }
    for name in ("allOf", "anyOf", "oneOf", "prefixItems"):
        array = result.get(name)
        if isinstance(array, list):
            result[name] = [
                schema_context(value) if isinstance(value, dict) else value for value in array
            ]
    for name in (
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
    ):
        child = result.get(name)
        if isinstance(child, dict):
            result[name] = schema_context(child)
    return result


_REF = "$s"
_MAPS = ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas")
_LISTS = ("allOf", "anyOf", "oneOf", "prefixItems")
_SINGLES = (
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
SCHEMA_FRAGMENT_ENCODING: Mapping[str, str] = MappingProxyType(
    {
        "profile": "gridcrew.json-schema.shared-fragments.v1",
        "reference_key": _REF,
        "expand": (
            "Replace objects containing only $s with their schema_fragments value "
            "recursively before interpreting JSON Schema $ref."
        ),
    }
)


def _bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _bounded(value: object) -> None:
    decode_json(_bytes(value), max_bytes=65536, max_depth=32, max_nodes=8192)


def _schema_map(node: Any, visit: Callable[[dict[str, Any]], dict[str, Any] | None]) -> Any:
    if not isinstance(node, dict):
        return copy.deepcopy(node)
    changed = visit(node)
    if changed is not None:
        return changed
    result = copy.deepcopy(node)
    for key in _MAPS:
        if isinstance(node.get(key), dict):
            result[key] = {name: _schema_map(value, visit) for name, value in node[key].items()}
    for key in _LISTS:
        if isinstance(node.get(key), list):
            result[key] = [_schema_map(value, visit) for value in node[key]]
    for key in _SINGLES:
        if isinstance(node.get(key), dict):
            result[key] = _schema_map(node[key], visit)
    return result


def expand_schema_roots(
    roots: Sequence[dict[str, Any]], fragments: Mapping[str, dict[str, Any]]
) -> tuple[dict[str, Any], ...]:
    """Expand only schema positions, rejecting ambiguous, cyclic or oversized graphs."""
    if len(fragments) > 30 or any(
        not isinstance(key, str) or not isinstance(value, dict) for key, value in fragments.items()
    ):
        raise ValueError("Invalid schema fragment inventory")
    _bounded({"roots": roots, "fragments": dict(fragments)})
    nodes = 0
    size = 0

    def expand(value: Any, mode: str, ancestry: tuple[str, ...], depth: int) -> Any:
        nonlocal nodes, size
        if mode == "schema" and isinstance(value, dict) and _REF in value:
            key = value[_REF]
            if (
                set(value) != {_REF}
                or not isinstance(key, str)
                or key not in fragments
                or key in ancestry
            ):
                raise ValueError("Unknown, ambiguous or cyclic schema fragment")
            return expand(fragments[key], "schema", (*ancestry, key), depth)
        nodes += 1
        size += 2 if isinstance(value, (dict, list)) else len(_bytes(value))
        if nodes > 8192 or size > 65536 or depth > 32:
            raise ValueError("Expanded schema exceeds its bounded envelope")
        if isinstance(value, dict):
            result = {}
            for key, child in value.items():
                size += len(_bytes(key)) + 2
                child_mode = (
                    "schema"
                    if mode == "map" or (mode == "schema" and key in _SINGLES)
                    else "map"
                    if mode == "schema" and key in _MAPS
                    else "array"
                    if mode == "schema" and key in _LISTS
                    else "literal"
                )
                result[key] = expand(child, child_mode, ancestry, depth + 1)
            return result
        if isinstance(value, list):
            size += len(value)
            return [
                expand(child, "schema" if mode == "array" else "literal", ancestry, depth + 1)
                for child in value
            ]
        return value

    if any(not isinstance(root, dict) for root in roots):
        raise ValueError("Schema roots must be objects")
    result = tuple(cast(dict[str, Any], expand(root, "schema", (), 0)) for root in roots)
    _bounded(result)
    return result


def _graph_cost(roots: Sequence[dict[str, Any]], fragments: dict[str, dict[str, Any]]) -> int:
    graph: dict[str, object] = {"schemas": roots}
    if fragments:
        graph.update(schema_fragments=fragments, schema_encoding=dict(SCHEMA_FRAGMENT_ENCODING))
    # System JSON is a string within Chat messages; account for that quote escaping.
    return len(_bytes(_bytes(graph).decode()))


def factor_schema_roots(
    original: Sequence[dict[str, Any]],
) -> tuple[tuple[dict[str, Any], ...], dict[str, dict[str, Any]]]:
    """Share exact repeated schema nodes without removing annotations or constraints."""
    _bounded(original)
    roots_raw, pool_raw = _factor_schema_bytes(_bytes(original))
    # Only bounded schemas enter the cache. No actor, authorization, model
    # context or business source is retained. Immutable serialized results keep
    # subsequent callers from modifying another caller's canonical schemas.
    return tuple(json.loads(roots_raw)), json.loads(pool_raw)


@lru_cache(maxsize=32)
def _factor_schema_bytes(original_raw: bytes) -> tuple[bytes, bytes]:
    original = json.loads(original_raw)

    def collision(node: dict[str, Any]) -> None:
        if _REF in node:
            raise ValueError("Reserved fragment marker exists in an original schema position")

    roots = tuple(cast(dict[str, Any], _schema_map(root, collision)) for root in original)
    fragments: dict[str, dict[str, Any]] = {}
    for _ in range(30):
        counts: Counter[bytes] = Counter()

        def count(node: dict[str, Any], counts: Counter[bytes] = counts) -> None:
            raw = _bytes(node)
            if set(node) != {_REF} and len(raw) >= 40:
                counts[raw] += 1

        for root in (*roots, *fragments.values()):
            _schema_map(root, count)
        old_cost = _graph_cost(roots, fragments)
        best: tuple[int, bytes, tuple[dict[str, Any], ...], dict[str, dict[str, Any]]] | None = None
        for raw, occurrences in sorted(counts.items()):
            if occurrences < 2:
                continue
            key = f"s{len(fragments)}"

            def replace(
                node: dict[str, Any], raw: bytes = raw, key: str = key
            ) -> dict[str, Any] | None:
                return {_REF: key} if _bytes(node) == raw else None

            next_roots = tuple(cast(dict[str, Any], _schema_map(root, replace)) for root in roots)
            next_fragments = {
                name: cast(dict[str, Any], _schema_map(value, replace))
                for name, value in fragments.items()
            }
            next_fragments[key] = json.loads(raw)
            cost = _graph_cost(next_roots, next_fragments)
            candidate = (cost, raw, next_roots, next_fragments)
            if cost < old_cost and (best is None or candidate[:2] < best[:2]):
                best = candidate
        if best is None:
            break
        _, _, roots, fragments = best
    if _bytes(expand_schema_roots(roots, fragments)) != _bytes(original):
        raise ValueError("Schema fragments do not reproduce the original ordered schema bytes")
    return _bytes(roots), _bytes(fragments)


def fragment_context(system: Mapping[str, Any]) -> dict[str, Any]:
    """Encode the complete output/capability schemas; other context is copied exactly."""
    result = copy.deepcopy(dict(system))
    roots = [result["output_json_schema"]]
    capabilities = result.get("capabilities")
    if not isinstance(capabilities, list) or any(not isinstance(cap, dict) for cap in capabilities):
        raise ValueError("Fragment context requires its complete capability schemas")
    for capability in capabilities:
        roots.extend((capability["input_json_schema"], capability["output_json_schema"]))
    if any(not isinstance(root, dict) for root in roots):
        raise ValueError("Fragment context requires object schemas")
    shared, pool = factor_schema_roots(roots)
    result["profile"] = "gridcrew.model.acceptance-context.v3"
    result["output_json_schema"] = shared[0]
    for index, capability in enumerate(capabilities):
        capability["input_json_schema"], capability["output_json_schema"] = shared[
            1 + 2 * index : 3 + 2 * index
        ]
    result["schema_fragments"] = pool
    result["schema_encoding"] = dict(SCHEMA_FRAGMENT_ENCODING)
    return result


def validate_fragment_context(system: Mapping[str, Any]) -> None:
    """Require the exact reversible v3 representation, including its canonical fragment pool."""
    if (
        system.get("profile") != "gridcrew.model.acceptance-context.v3"
        or system.get("schema_encoding") != dict(SCHEMA_FRAGMENT_ENCODING)
        or not isinstance(system.get("schema_fragments"), dict)
    ):
        raise ValueError("Unknown schema fragment context")
    capabilities = system.get("capabilities")
    if not isinstance(capabilities, list) or any(not isinstance(cap, dict) for cap in capabilities):
        raise ValueError("Invalid schema fragment capabilities")
    roots = [system.get("output_json_schema")]
    for capability in capabilities:
        roots.extend((capability.get("input_json_schema"), capability.get("output_json_schema")))
    if any(not isinstance(root, dict) for root in roots):
        raise ValueError("Invalid schema fragment roots")
    pool = system["schema_fragments"]
    expanded = expand_schema_roots(cast(list[dict[str, Any]], roots), pool)
    canonical_roots, canonical_pool = factor_schema_roots(expanded)
    if _bytes(canonical_roots) != _bytes(roots) or _bytes(canonical_pool) != _bytes(pool):
        raise ValueError("Schema fragment pool is not the exact canonical representation")
