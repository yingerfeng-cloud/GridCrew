"""Versioned model view of existing V2 validators, never an execution permission."""

import copy
from typing import Any


def typed_decision_schema_context(schema: dict[str, Any]) -> dict[str, Any]:
    """Expose reference-kind constraints already enforced by AgentDecision validators.

    V2's published schema and parser remain unchanged. Prompt V9 alone selects
    this stricter model-facing view. Keep $defs at the root so all original $ref
    paths resolve, including after reversible schema-fragment encoding.
    """
    result = copy.deepcopy(schema)
    constraint = {
        "properties": {
            "position_reference": {"properties": {"kind": {"const": "position"}}},
            "selected_skill": {
                "anyOf": [
                    {"type": "null"},
                    {"type": "object", "properties": {"kind": {"const": "skill"}}},
                ]
            },
            "plan": {
                "items": {
                    "properties": {
                        "capability": {"properties": {"kind": {"enum": ["skill", "tool"]}}}
                    }
                }
            },
        }
    }
    result["allOf"] = [*result.get("allOf", []), constraint]
    return result
