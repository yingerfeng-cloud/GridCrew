"""Bounded JSON decoding shared by software contracts; errors never echo payloads."""

from __future__ import annotations

import json
import math
from typing import NoReturn, cast

from pydantic import JsonValue


class JsonShapeError(ValueError):
    pass


def _object(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    result: dict[str, JsonValue] = {}
    for key, value in pairs:
        if key in result:
            raise JsonShapeError("duplicate_key")
        result[key] = value
    return result


def _nonfinite(_: str) -> NoReturn:
    raise JsonShapeError("nonfinite_number")


def decode_json(
    raw: str | bytes, *, max_bytes: int = 65536, max_depth: int = 16, max_nodes: int = 4096
) -> JsonValue:
    """Reject ambiguous, oversized and non-finite data before schema validation."""

    if any(type(value) is not int or value < 1 for value in (max_bytes, max_depth, max_nodes)):
        raise ValueError("JSON limits must be positive integers")
    try:
        encoded = raw.encode("utf-8") if isinstance(raw, str) else raw
        if len(encoded) > max_bytes:
            raise JsonShapeError("byte_limit")
        value = cast(
            JsonValue,
            json.loads(
                encoded.decode("utf-8"), object_pairs_hook=_object, parse_constant=_nonfinite
            ),
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise JsonShapeError("invalid_json") from error
    stack: list[tuple[JsonValue, int]] = [(value, 0)]
    nodes = 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if nodes > max_nodes:
            raise JsonShapeError("node_limit")
        if depth > max_depth:
            raise JsonShapeError("depth_limit")
        if isinstance(item, float) and not math.isfinite(item):
            raise JsonShapeError("nonfinite_number")
        if isinstance(item, dict):
            try:
                for key in item:
                    key.encode("utf-8")
            except UnicodeError:
                raise JsonShapeError("invalid_unicode") from None
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
        elif isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeError:
                raise JsonShapeError("invalid_unicode") from None
    return value
