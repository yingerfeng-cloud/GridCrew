"""Lossless wire-only metadata factoring, selected by owned governance V25.

Artifact references, source order, facts, schemas and instructions retain their
values. This codec neither grants authority nor changes the visible estimator.
Historical governance profiles keep their original provider bytes.
"""

from __future__ import annotations

import copy
import json
from typing import Any


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _references(system: dict[str, Any]) -> bool:
    table = system.get("capabilities")
    if not isinstance(table, dict) or "reference_columns" in table:
        return False
    columns, rows = table.get("columns"), table.get("rows")
    if not isinstance(columns, list) or "reference" not in columns or not rows:
        return False
    index = columns.index("reference")
    if not isinstance(rows, list) or any(
        not isinstance(row, list) or len(row) != len(columns) or not isinstance(row[index], dict)
        for row in rows
    ):
        return False
    reference_columns = list(rows[0][index])
    if not reference_columns or any(list(row[index]) != reference_columns for row in rows):
        return False
    table["reference_columns"] = reference_columns
    for row in rows:
        row[index] = [row[index][key] for key in reference_columns]
    return True


def _sources(user: dict[str, Any]) -> tuple[bool, bool]:
    sources = user.get("sources")
    if (
        "source_defaults" in user
        or not isinstance(sources, list)
        or len(sources) < 2
        or any(not isinstance(source, dict) for source in sources)
    ):
        return False, False
    defaults = {}
    for key in ("media_type", "source_view", "raw_content_exported", "line_count"):
        if key in sources[0] and all(
            key in source and _json(source[key]) == _json(sources[0][key]) for source in sources
        ):
            defaults[key] = sources[0][key]
    if defaults:
        user["source_defaults"] = defaults
        for source in sources:
            for key in defaults:
                del source[key]

    def has_same_checksum(source: dict[str, Any]) -> bool:
        artifact, facts = source.get("artifact"), source.get("facts")
        if not isinstance(artifact, dict) or not isinstance(facts, dict):
            return False
        document = facts.get("document")
        checksum = artifact.get("checksum")
        return (
            isinstance(document, dict)
            and isinstance(checksum, str)
            and len(checksum) == 64
            and all(char in "0123456789abcdef" for char in checksum)
            and document.get("expected_checksum") == checksum
        )

    checksums = all(has_same_checksum(source) for source in sources)
    if checksums:
        for source in sources:
            del source["facts"]["document"]["expected_checksum"]
    return bool(defaults), checksums


def compact_wire_metadata(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Factor owned technical fields only when the complete message bytes shrink."""
    if (
        len(messages) < 2
        or messages[0].get("role") != "system"
        or messages[1].get("role") != "user"
    ):
        raise ValueError("native_wire_metadata_frames_invalid")
    system, user = json.loads(messages[0]["content"]), json.loads(messages[1]["content"])
    if not isinstance(system, dict) or not isinstance(user, dict) or "wire_encoding" in system:
        raise ValueError("native_wire_metadata_context_invalid")
    instructions = []
    if _references(system):
        instructions.append("References use capabilities.reference_columns.")
    defaults, checksums = _sources(user)
    if defaults:
        instructions.append("Sources override source_defaults.")
    if checksums:
        instructions.append("Omitted facts.document.expected_checksum=artifact.checksum.")
    if not instructions:
        return messages
    system["wire_encoding"] = " ".join(instructions)
    result = copy.deepcopy(messages)
    result[0]["content"], result[1]["content"] = _json(system), _json(user)
    return result if len(_json(result).encode()) < len(_json(messages).encode()) else messages
