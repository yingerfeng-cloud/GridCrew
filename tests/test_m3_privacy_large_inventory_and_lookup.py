"""Complete-source regression: large inventories and non-quadratic exact joins."""

from typing import Any

import pytest
from gridcrew_contracts.evaluation_privacy_runtime import NATIVE_WINDOW_MAX_EVENTS
from gridcrew_contracts.evaluation_privacy_sources import (
    PrivacySourceFaceInventory,
    PrivacySourceMember,
)
from gridcrew_observability.privacy_sealed_host import _native_lookup
from pydantic import ValidationError


def test_actual_run_inventory_size_is_complete_without_a_privacy_approval() -> None:
    members = tuple(
        PrivacySourceMember(member_id=f"{n:064x}", source_checksum=f"{n + 1:064x}")
        for n in range(115832)
    )
    inventory = PrivacySourceFaceInventory(
        face="telemetry", expected=members, observed=members, status="inventory_observed"
    )
    assert inventory.expected == inventory.observed == members
    assert inventory.privacy == "not_established"
    with pytest.raises(ValidationError, match="differences"):
        PrivacySourceFaceInventory(
            face="telemetry", expected=members, observed=members[:-1], status="inventory_observed"
        )


def test_complete_native_record_bound_still_rejects_unbounded_member_inventory() -> None:
    member = PrivacySourceMember(member_id="0" * 64, source_checksum="1" * 64)
    with pytest.raises(ValidationError, match="at most 1048576"):
        PrivacySourceFaceInventory(
            face="telemetry",
            expected=None,
            observed=(member,) * (NATIVE_WINDOW_MAX_EVENTS + 1),
            status="unavailable",
        )


def test_native_join_indexes_once_and_keeps_all_duplicate_rows_in_order() -> None:
    rows = [{"sequence": number % 100} for number in range(1000)]
    calls = 0

    def key_of(row: dict[str, int]) -> object:
        nonlocal calls
        calls += 1
        return row["sequence"]

    cache: dict[tuple[str, int], tuple[object, dict[object, list[Any]] | None]] = {}
    for key in range(100):
        assert _native_lookup(rows, key_of, key, cache, "receiver") == [
            row for row in rows if row["sequence"] == key
        ]
    assert calls == len(rows)


@pytest.mark.parametrize("key", [[1], 1.0, None, True])
def test_irregular_native_keys_keep_original_equality_and_duplicate_semantics(key: Any) -> None:
    rows = [{"sequence": key}, {"sequence": 1}, {"sequence": key}]
    assert _native_lookup(rows, lambda row: row["sequence"], key, {}, "irregular") == [
        row for row in rows if row["sequence"] == key
    ]
