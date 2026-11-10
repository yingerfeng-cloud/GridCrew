"""Provider-only constraints for JSON carried inside an argument string.

This lexer excludes bare text and invalid string escapes. It is deliberately
not a JSON parser: the unchanged server parser and semantic checks remain final.
Nothing repairs, fills, or rewrites a model response.
"""

from __future__ import annotations

import copy
from collections import Counter
from typing import Any, cast

# A single-character numeric alphabet avoids ambiguous repetitions of numeric
# tokens. Full number syntax, delimiters and nesting are checked by decode_json.
JSON_ARGUMENT_LEXEMES = (
    r'^[ \t\r\n]*\{(?:"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"'
    r"|true|false|null|[{}\[\],: \t\r\n0-9+.eE-])*\}[ \t\r\n]*$"
)

# The V26 supplier stopped before entering this string, despite a 4096-token
# allowance. Keep that exact historical pattern and try the equivalent JSON
# Schema spelling: Unicode escapes for control ranges and literal brace sets.
# This is a dialect-compatibility candidate, not proof the supplier accepts it.
PORTABLE_JSON_ARGUMENT_LEXEMES = (
    r'^[ \t\r\n]*[{](?:"(?:[^"\\\u0000-\u001f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"'
    r"|true|false|null|[{}\[\],: \t\r\n0-9+.eE-])*[}][ \t\r\n]*$"
)


def compact_single_use_definitions(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline single-use acyclic schemas without changing any used constraint.

    References with siblings, relative/dynamic scope and cycles stay in place.
    Traversal visits schema positions only, never enum/const business literals.
    """
    from gridcrew_model_gateway.native_output import _schema_map

    value = copy.deepcopy(schema)
    declared = value.get("$defs")
    if not isinstance(declared, dict):
        return value
    definitions: dict[str, Any] = declared
    scoped = False

    def find_scope(child: dict[str, Any]) -> None:
        nonlocal scoped
        scoped |= bool({"$id", "$anchor", "$dynamicRef", "$dynamicAnchor"} & child.keys())

    _schema_map(value, find_scope)
    if scoped:
        return value

    def references(node: dict[str, Any]) -> list[tuple[str, bool]]:
        result: list[tuple[str, bool]] = []

        def visit(child: dict[str, Any]) -> None:
            ref = child.get("$ref")
            if isinstance(ref, str):
                if (
                    not ref.startswith("#/$defs/")
                    or ref.removeprefix("#/$defs/") not in definitions
                ):
                    raise ValueError("argument_schema_reference_unavailable")
                result.append((ref.removeprefix("#/$defs/"), set(child) == {"$ref"}))

        _schema_map(node, visit)
        return result

    # Drop only unreachable technical definitions, as the existing native
    # projection does. They do not constrain an instance of the root schema.
    pending = [name for name, _ in references({k: v for k, v in value.items() if k != "$defs"})]
    reachable: set[str] = set()
    while pending:
        name = pending.pop()
        if name not in reachable:
            reachable.add(name)
            pending.extend(child for child, _ in references(definitions[name]))
    value["$defs"] = {name: node for name, node in definitions.items() if name in reachable}
    definitions = value["$defs"]

    for _ in range(len(definitions)):
        usages = references(value)
        counts = Counter(name for name, _ in usages)
        pure = {name for name, only in usages if only}
        selected: str | None = None

        def cyclic(name: str, current: dict[str, Any] = definitions) -> bool:
            pending = [child for child, _ in references(current[name])]
            seen: set[str] = set()
            while pending:
                child = pending.pop()
                if child == name:
                    return True
                if child not in seen:
                    seen.add(child)
                    pending.extend(ref for ref, _ in references(current[child]))
            return False

        for name, node in definitions.items():
            scoped = False

            def scope(child: dict[str, Any]) -> None:
                nonlocal scoped
                scoped |= bool({"$id", "$anchor", "$dynamicRef", "$dynamicAnchor"} & child.keys())

            _schema_map(node, scope)
            if counts[name] == 1 and name in pure and not cyclic(name) and not scoped:
                selected = name
                break
        if selected is None:
            break
        replacement = definitions[selected]

        def inline(
            node: dict[str, Any],
            target: str = cast(str, selected),
            body: dict[str, Any] = replacement,
        ) -> dict[str, Any] | None:
            if node == {"$ref": "#/$defs/" + target}:
                return copy.deepcopy(body)
            return None

        value = cast(dict[str, Any], _schema_map(value, inline))
        del value["$defs"][selected]
        definitions = value["$defs"]
    return value


def constrain_argument_lexemes(schema: dict[str, Any], *, portable: bool = False) -> dict[str, Any]:
    """Constrain generation only; keep the canonical output contract unchanged."""
    from gridcrew_model_gateway.native_catalog import _definition

    value = copy.deepcopy(schema)
    step = _definition(value, value["properties"]["plan"]["items"])
    original = step["properties"]["arguments_json"]
    field = copy.deepcopy(_definition(value, original) if "$ref" in original else original)
    if field.get("type") != "string" or "pattern" in field:
        raise ValueError("argument_schema_string_contract_changed")
    field["pattern"] = PORTABLE_JSON_ARGUMENT_LEXEMES if portable else JSON_ARGUMENT_LEXEMES
    step["properties"]["arguments_json"] = field
    return compact_single_use_definitions(value)
