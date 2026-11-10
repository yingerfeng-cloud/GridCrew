"""Source-integrity and immutable migration checks; no actual provider calls."""

from importlib import import_module
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_contracts.calibration_test_costs import CalibrationTestCostDocument
from gridcrew_persistence.calibration_test_costs import SqlCalibrationTestCosts

from tests.test_m3_calibration_receipts import Blobs


def test_calibration_migration_preserves_complete_original_budget_guard() -> None:
    migration = import_module("migrations.versions.0106_m3_calibration_test_costs")
    before, after = migration.original_body(), migration.updated_body()
    assert before.lstrip().startswith("BEGIN") and after.lstrip().startswith("BEGIN")
    assert "CREATE OR REPLACE FUNCTION" not in before
    # This literal adds an OR branch inside the original NOT EXISTS predicate.
    # Keep its delimiters self-contained before asking PostgreSQL to compile it.
    import re

    literal = re.sub(r"'(?:[^']|'')*'", "''", migration.NEW)
    depth = 0
    for char in literal:
        depth += (char == "(") - (char == ")")
        assert depth >= 0
    assert depth == 0
    assert before.count(migration.OLD) == after.count(migration.NEW) == 1
    assert after.replace(migration.NEW, migration.OLD, 1) == before
    assert "original_immutable_calibration_stop" in after
    assert "all_sends.run_id=ct.run_id)=1" in after
    assert "actual_cost_status'='unknown'" in after
    assert "diagnostic test calculation history prevents downgrade" in migration.DOWNGRADE_GUARD


@pytest.mark.parametrize("damage", ["size", "hash", "bytes", "empty", "oversize"])
async def test_changed_or_missing_raw_source_cannot_be_calculated(damage: str) -> None:
    import hashlib

    blobs = Blobs()
    raw = b"complete original"
    digest = hashlib.sha256(raw).hexdigest()
    blobs.put_bytes("original", raw, media_type="application/octet-stream", checksum=digest)
    calculator = SqlCalibrationTestCosts(None, blobs, None, None, None)  # type: ignore[arg-type]
    size, expected, maximum = len(raw), digest, 100
    if damage == "size":
        size += 1
    elif damage == "hash":
        expected = "0" * 64
    elif damage == "bytes":
        blobs.values["original"] = b"changed original!"
    elif damage == "empty":
        size = 0
    else:
        maximum = len(raw) - 1
    with pytest.raises(InvalidMutation, match="raw_source_changed"):
        await calculator._raw("original", size, expected, maximum)


async def test_test_calculation_is_default_closed_before_any_source_read() -> None:
    calculator = SqlCalibrationTestCosts(None, None, None, None, None)  # type: ignore[arg-type]
    with pytest.raises(InvalidMutation, match="disabled"):
        await calculator.assert_available(None, uuid4())  # type: ignore[arg-type]


def test_calculation_document_cannot_certify_metering_billing_or_missing_usage() -> None:
    fields: dict[str, Any] = CalibrationTestCostDocument.model_fields
    assert fields["metering_status"].default == "unverified"
    assert fields["actual_cost_status"].default == "unknown"
    assert fields["actual_amount_cny"].default is None
    assert "closed_at" not in fields and "native_status" not in fields
