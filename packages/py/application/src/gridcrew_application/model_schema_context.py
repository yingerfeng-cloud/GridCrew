"""Compact model context by omitting JSON Schema title annotations only."""

from typing import Any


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
