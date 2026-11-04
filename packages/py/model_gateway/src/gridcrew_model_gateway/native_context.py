"""Lossless v9 schema metadata compaction, selected only by owned governance.

Only schema positions are visited. Business property names and literal values
are never rewritten. Unsupported reference dialects retain their original bytes.
"""

from __future__ import annotations

import copy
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
