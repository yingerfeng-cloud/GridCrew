"""Lossless v9 schema metadata compaction, selected only by owned governance.

Only schema positions are visited. Business property names and literal values
are never rewritten. Unsupported reference dialects retain their original bytes.
"""

from __future__ import annotations

import copy
import json
from collections import Counter
from typing import Any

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
    "items",
}
DECODE = (
    "Schema=[codes,values...]; 0-9A-Za-z-_ index keys; type/$ref index types/refs. "
    "In schema positions only, required=true means all properties in order. "
    "Expand sole $s via schema_fragments before $ref; retain literal names/values."
)

REVIEW_DECODE = (
    "Schema=[codes,values...]; codes index keys via 0-9A-Za-z-_. "
    "type=types[i]; $ref=#/$defs/+refs[i]. "
    "properties use property_names aliases; required=true:all,int[]:sorted-name indices. "
    "Expand sole $s via schema_fragments then $ref; other names/values literal."
)
SHARED_FRAGMENT_ENCODING = {
    "profile": "gridcrew.json-schema.shared-fragments.v1",
    "reference_key": "$s",
    "expand": (
        "Replace objects containing only $s with their schema_fragments value recursively "
        "before interpreting JSON Schema $ref."
    ),
}


def review_required_indices(original: dict[str, Any], *, expand: bool = False) -> dict[str, Any]:
    """Reversibly index required names and repeated schema property names.

    This is a late wire projection. Canonical catalog/source/output constraints have
    already been built from the complete original context. Older contexts keep v3.
    """
    result = copy.deepcopy(original)
    metadata = result.get("schema_node_encoding", {})
    expected = "v4" if expand else "v3"
    if metadata.get("profile") != "gridcrew.json-schema.ordered-nodes." + expected:
        return result
    # project_context() removes the shared-fragment legend from native output;
    # the ordered-node decoder already contains that instruction. Canonical
    # contexts retain the known legend, and unknown dialects stay untouched.
    if not expand and result.get("schema_encoding") not in (None, SHARED_FRAGMENT_ENCODING):
        return result
    refs = metadata["refs"]
    if not expand and any(
        not isinstance(ref, str) or not ref.startswith("#/$defs/") for ref in refs
    ):
        return result
    keys = metadata["keys"]
    aliases: dict[str, str] = metadata.get("property_names", {}) if expand else {}
    if (
        not isinstance(aliases, dict)
        or any(not isinstance(k, str) or not isinstance(v, str) for k, v in aliases.items())
        or len(set(aliases.values())) != len(aliases)
        or set(aliases).intersection(aliases.values())
    ):
        raise ValueError("review_schema_property_aliases_invalid")
    names_to_aliases: dict[str, str] = {}
    property_counts: Counter[str] = Counter()
    roots: list[tuple[Any, Any]] = []
    if "output_json_schema" in result:
        roots.append((result, "output_json_schema"))
    capabilities = result["capabilities"]
    if isinstance(capabilities, dict):
        for row in capabilities["rows"]:
            for name in ("input_json_schema", "output_json_schema"):
                roots.append((row, capabilities["columns"].index(name)))
    else:
        for row in capabilities:
            for name in ("input_json_schema", "output_json_schema"):
                roots.append((row, name))
    roots.extend((result["schema_fragments"], name) for name in result["schema_fragments"])
    visited = 0

    def literal_property_name(name: str) -> str:
        return aliases.get(name, name)

    def walk(node: Any, depth: int = 0, *, collect: bool = False) -> Any:
        nonlocal visited
        visited += 1
        if visited > 8192 or depth > 32:
            raise ValueError("review_schema_graph_bound")
        if isinstance(node, bool):
            return node
        if (
            not isinstance(node, list)
            or not node
            or not isinstance(node[0], str)
            or len(node) != len(node[0]) + 1
            or len(set(node[0])) != len(node[0])
        ):
            raise ValueError("review_schema_node_invalid")
        fields = {}
        for code, value in zip(node[0], node[1:], strict=True):
            index = SYMBOLS.find(code)
            if not 0 <= index < len(keys):
                raise ValueError("review_schema_key_invalid")
            fields[keys[index]] = value
        properties = fields.get("properties")
        names = (
            sorted(literal_property_name(name) for name in properties)
            if isinstance(properties, dict)
            else None
        )
        if collect and isinstance(properties, dict):
            property_counts.update(properties.keys())
        values = []
        for code, value in zip(node[0], node[1:], strict=True):
            key = keys[SYMBOLS.index(code)]
            if (
                not collect
                and key == "required"
                and isinstance(value, list)
                and value
                and names is not None
            ):
                if expand and all(type(item) is int for item in value):
                    if any(not 0 <= item < len(names) for item in value):
                        raise ValueError("review_schema_required_index_invalid")
                    value = [names[item] for item in value]
                elif not expand and all(isinstance(item, str) and item in names for item in value):
                    value = [names.index(item) for item in value]
            elif key in MAPS and isinstance(value, dict):
                replacements = (
                    (aliases if expand else names_to_aliases)
                    if key == "properties" and not collect
                    else {}
                )
                value = {
                    replacements.get(name, name): walk(child, depth + 1, collect=collect)
                    for name, child in value.items()
                }
            elif key in ARRAYS and isinstance(value, list):
                value = [walk(child, depth + 1, collect=collect) for child in value]
            elif key in SINGLES and isinstance(value, (list, bool)):
                value = (
                    [walk(child, depth + 1, collect=collect) for child in value]
                    if key == "items"
                    and isinstance(value, list)
                    and (not value or not isinstance(value[0], str))
                    else walk(value, depth + 1, collect=collect)
                )
            values.append(value)
        return [node[0], *values]

    if not expand:
        for parent, index in roots:
            walk(parent[index], collect=True)
        visited = 0
        available = iter(symbol for symbol in SYMBOLS if symbol not in property_counts)
        for name, count in sorted(property_counts.items()):
            # Each alias costs its complete, literal spelling in the one table;
            # single-use/short names remain literal. Avoid all literal keys.
            if (len(json.dumps(name, ensure_ascii=False).encode()) - 3) * count <= (
                len(json.dumps(name, ensure_ascii=False).encode()) + 5
            ):
                continue
            alias = next(available, None)
            if alias is None:
                break
            aliases[alias] = name
            names_to_aliases[name] = alias
    for parent, index in roots:
        parent[index] = walk(parent[index])
    if expand:
        metadata.update(profile="gridcrew.json-schema.ordered-nodes.v3", decode=DECODE)
        metadata["refs"] = ["#/$defs/" + ref for ref in refs]
        metadata.pop("property_names", None)
    else:
        metadata.update(profile="gridcrew.json-schema.ordered-nodes.v4", decode=REVIEW_DECODE)
        metadata["refs"] = [ref.removeprefix("#/$defs/") for ref in refs]
        if aliases:
            metadata["property_names"] = aliases
    return result


def compact_review_context(original: dict[str, Any]) -> dict[str, Any]:
    """Project registry technical hashes after canonical constraints are fixed.

    The model selects the original registry entry through V3 argument keys. The
    server retains its full references, hashes and schemas for expansion/checks.
    Artifact/source checksums and all business values remain in the wire body.
    """
    result = review_required_indices(original)
    # These registry/protocol identities are pinned and checked in the canonical
    # server request, not model-selected parameters. Keep every duty, limit,
    # policy instruction, publication proposal and semantic catalog entry.
    result.pop("profile", None)
    for field in ("profile", "policy_checksum"):
        result.get("governance", {}).pop(field, None)
    for field in ("profile", "catalog_version"):
        result.get("semantic_catalog", {}).pop(field, None)
    capabilities = result["capabilities"]
    if isinstance(capabilities, dict):
        columns = capabilities["columns"]
        reference_index = columns.index("reference")
        checksum_index = columns.index("input_schema_checksum")
        for row in capabilities["rows"]:
            del row[reference_index]["checksum"]
            del row[checksum_index]
        del columns[checksum_index]
    else:
        for capability in capabilities:
            del capability["reference"]["checksum"]
            del capability["input_schema_checksum"]
    return result


def capability_table(context: dict[str, Any]) -> None:
    """Factor repeated keys only when the exact column/row table is shorter."""
    import json

    capabilities = context["capabilities"]
    if not isinstance(capabilities, list) or not capabilities:
        return
    columns = list(capabilities[0])
    if not all(list(row) == columns for row in capabilities):
        return
    table = {"columns": columns, "rows": [[row[key] for key in columns] for row in capabilities]}

    def encode(value: object) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    if len(encode(table)) < len(encode(capabilities)):
        context["capabilities"] = table


def compact_context(original: dict[str, Any]) -> dict[str, Any]:
    """Reindex technical metadata and encode complete required lists reversibly."""
    result = copy.deepcopy(original)
    metadata = result["schema_node_encoding"]
    keys, refs = metadata["keys"], metadata["refs"]
    prefixes: dict[int, str] = {}
    for i, ref in enumerate(refs):
        if ref is None:
            continue
        prefix = next((p for p in ("#/$defs/", "#/definitions/") if ref.startswith(p)), None)
        if prefix is None or "/" in ref[len(prefix) :]:
            return result
        prefixes[i] = prefix
    key_map = {old: new for new, old in enumerate(i for i, v in enumerate(keys) if v is not None)}
    ref_map = {old: new for new, old in enumerate(i for i, v in enumerate(refs) if v is not None)}
    aliases: dict[str, str] = {}
    nodes = 0

    def alias(name: str) -> str:
        if name not in aliases:
            i = len(aliases)
            alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
            aliases[name] = alphabet[i] if i < len(alphabet) else "d" + format(i, "x")
        return aliases[name]

    def walk(node: Any, depth: int = 0) -> Any:
        nonlocal nodes
        nodes += 1
        if nodes > 8192 or depth > 32:
            raise ValueError("native_context_schema_bound")
        if isinstance(node, bool):
            return node
        if (
            not isinstance(node, list)
            or not node
            or not isinstance(node[0], str)
            or len(node) != len(node[0]) + 1
            or len(set(node[0])) != len(node[0])
        ):
            raise ValueError("native_context_schema_node_invalid")
        fields: dict[str, Any] = {}
        for code, value in zip(node[0], node[1:], strict=True):
            index = SYMBOLS.find(code)
            if index not in key_map:
                raise ValueError("native_context_schema_key_invalid")
            fields[keys[index]] = value
        codes, values = "", []
        for code, value in zip(node[0], node[1:], strict=True):
            index = SYMBOLS.index(code)
            key = keys[index]
            codes += SYMBOLS[key_map[index]]
            if key == "$ref":
                if type(value) is not int or value not in ref_map:
                    raise ValueError("native_context_schema_ref_invalid")
                value = ref_map[value]
            elif key in MAPS and isinstance(value, dict):
                value = {
                    alias(name) if key in {"$defs", "definitions"} else name: walk(child, depth + 1)
                    for name, child in value.items()
                }
            elif key in ARRAYS and isinstance(value, list):
                value = [walk(child, depth + 1) for child in value]
            elif key in SINGLES:
                if (
                    key == "items"
                    and isinstance(value, list)
                    and (not value or not isinstance(value[0], str))
                ):
                    value = [walk(child, depth + 1) for child in value]
                elif isinstance(value, (list, bool)):
                    value = walk(value, depth + 1)
            elif (
                key == "required"
                and isinstance(value, list)
                and value
                and isinstance(fields.get("properties"), dict)
                and value == list(fields["properties"])
            ):
                value = True
            values.append(copy.deepcopy(value))
        return [codes, *values]

    if "output_json_schema" in result:
        result["output_json_schema"] = walk(result["output_json_schema"])
    capabilities = result["capabilities"]
    if isinstance(capabilities, dict):
        for row in capabilities["rows"]:
            for field in ("input_json_schema", "output_json_schema"):
                i = capabilities["columns"].index(field)
                row[i] = walk(row[i])
    else:
        for capability in capabilities:
            for field in ("input_json_schema", "output_json_schema"):
                capability[field] = walk(capability[field])
    result["schema_fragments"] = {
        name: walk(node) for name, node in result["schema_fragments"].items()
    }
    new_refs = []
    for i, prefix in prefixes.items():
        name = refs[i][len(prefix) :].replace("~1", "/").replace("~0", "~")
        if name not in aliases:
            return copy.deepcopy(original)  # An unresolved ref must never bind to a new alias.
        new_refs.append(prefix + aliases[name])
    metadata.update(
        profile="gridcrew.json-schema.ordered-nodes.v3",
        keys=[key for key in keys if key is not None],
        refs=new_refs,
        decode=DECODE,
    )
    result["profile"] = "gridcrew.model.protocol-native-context.v2"
    return result
