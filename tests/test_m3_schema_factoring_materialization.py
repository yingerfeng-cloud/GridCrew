"""Pure schema reuse must preserve exact bytes, bounds and caller isolation."""

import copy
from typing import Any

import pytest
from gridcrew_application import model_schema_context as schemas


def roots() -> tuple[dict[str, Any], ...]:
    repeated = {
        "type": "object",
        "properties": {"value": {"type": "string", "minLength": 3}},
        "required": ["value"],
        "additionalProperties": False,
        "description": "Retain every exact schema annotation and ordered constraint. " * 6,
    }
    return ({"properties": {"left": repeated, "right": copy.deepcopy(repeated)}},)


def test_same_schema_is_factored_once_and_every_caller_owns_its_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schemas._factor_schema_bytes.cache_clear()
    calls = []
    original = schemas._graph_cost

    def count(*args: Any) -> int:
        calls.append(True)
        return original(*args)

    monkeypatch.setattr(schemas, "_graph_cost", count)
    source = roots()
    expected = schemas.factor_schema_roots(source)
    initial = len(calls)
    assert initial > 0 and expected[1]
    for _ in range(180):
        packed, pool = schemas.factor_schema_roots(source)
        assert (packed, pool) == expected
        assert schemas._bytes(schemas.expand_schema_roots(packed, pool)) == schemas._bytes(source)
        packed[0]["caller_mutation"] = True
        pool.clear()
    assert len(calls) == initial
    assert schemas.factor_schema_roots(source) == expected
    changed = copy.deepcopy(source)
    changed[0]["properties"]["left"]["properties"]["value"]["minLength"] = 4
    result = schemas.factor_schema_roots(changed)
    assert len(calls) > initial
    assert schemas._bytes(schemas.expand_schema_roots(*result)) == schemas._bytes(changed)


def test_cache_is_finite_and_uses_ordered_complete_input_bytes() -> None:
    schemas._factor_schema_bytes.cache_clear()
    for number in range(40):
        schemas.factor_schema_roots(({"const": number},))
    info = schemas._factor_schema_bytes.cache_info()
    assert info.maxsize == 32 and info.currsize == 32
    first = ({"type": "string", "minLength": 2},)
    reordered = ({"minLength": 2, "type": "string"},)
    assert schemas._bytes(schemas.factor_schema_roots(first)[0]) == schemas._bytes(first)
    assert schemas._bytes(schemas.factor_schema_roots(reordered)[0]) == schemas._bytes(reordered)


@pytest.mark.parametrize(
    "bad",
    [({"description": "x" * 65536},), ({"properties": {"bad": {"$s": "s0"}}},)],
)
def test_warm_cache_does_not_admit_oversized_or_ambiguous_schema(bad: Any) -> None:
    schemas.factor_schema_roots(roots())
    with pytest.raises(ValueError):
        schemas.factor_schema_roots(bad)
