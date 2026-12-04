"""Strict report-size/collection tests; never execution evidence for another suite."""

import copy
import json
import os
from pathlib import Path
from typing import Any

import pytest

from scripts import m3_software_results as gate

NODES = ["tests/test_gate.py::test_first", "tests/test_gate.py::test_second"]


def report() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "collected": list(NODES),
        "test_cases": [{"nodeid": node, "outcome": "passed"} for node in NODES],
        "passed": 2,
        "failed": 0,
        "skipped": 0,
        "unexpected": 0,
        "exit_code": 0,
    }


def write(tmp_path: Path, value: dict[str, Any] | None = None, raw: bytes | None = None) -> Path:
    directory = tmp_path.resolve() / "private-report"
    directory.mkdir(mode=0o700)
    path = directory / "actual.json"
    path.write_bytes(raw if raw is not None else json.dumps(value).encode())
    path.chmod(0o600)
    return path


def test_complete_exact_scope_has_small_payload_free_summary(tmp_path: Path) -> None:
    path = write(tmp_path, report())
    before = path.read_bytes()
    result = gate.verify_pytest_result(path, NODES)
    assert (
        result["passed"] == 2 and result["failed"] == result["skipped"] == result["unexpected"] == 0
    )
    assert result["report_bytes"] == len(before) and path.read_bytes() == before
    assert "test_cases" not in result and "collected" not in result
    assert result["required_files"] == ["tests/test_gate.py"]


@pytest.mark.parametrize(
    "field", ["passed", "failed", "skipped", "unexpected", "exit_code", "schema_version"]
)
def test_boolean_counters_are_never_integer_success(tmp_path: Path, field: str) -> None:
    value = report()
    value[field] = False
    with pytest.raises(ValueError, match="actual integers"):
        gate.verify_pytest_result(write(tmp_path, value), NODES)


@pytest.mark.parametrize(
    "field,value",
    [
        ("passed", 1),
        ("failed", 1),
        ("skipped", 1),
        ("unexpected", 1),
        ("exit_code", 1),
        ("schema_version", 2),
    ],
)
def test_nonpassing_or_incomplete_counts_cannot_pass(
    tmp_path: Path, field: str, value: int
) -> None:
    data = report()
    data[field] = value
    with pytest.raises(ValueError):
        gate.verify_pytest_result(write(tmp_path, data), NODES)


@pytest.mark.parametrize(
    "change",
    [
        "drop",
        "duplicate",
        "reorder",
        "rename",
        "wrong-outcome",
        "extra-case-data",
        "extra-report-data",
    ],
)
def test_no_case_omission_reordering_or_payload_can_be_laundered(
    tmp_path: Path, change: str
) -> None:
    value = report()
    if change == "drop":
        value["test_cases"].pop()
    elif change == "duplicate":
        value["test_cases"][1] = copy.deepcopy(value["test_cases"][0])
    elif change == "reorder":
        value["test_cases"].reverse()
    elif change == "rename":
        value["collected"][1] = "tests/test_gate.py::not_the_selected_case"
    elif change == "wrong-outcome":
        value["test_cases"][1]["outcome"] = "skipped"
    elif change == "extra-case-data":
        value["test_cases"][0]["raw_payload"] = "synthetic private text"
    elif change == "extra-report-data":
        value["asserted_pass"] = True
    with pytest.raises(ValueError):
        gate.verify_pytest_result(write(tmp_path, value), NODES)


@pytest.mark.parametrize(
    "nodes",
    [
        [],
        [NODES[0], NODES[0]],
        ["../outside.py::case"],
        ["/absolute.py::case"],
        ["unbound"],
        "not-a-collection",
    ],
)
def test_independent_collection_is_mandatory_and_safe(tmp_path: Path, nodes) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValueError):
        gate.verify_pytest_result(write(tmp_path, report()), nodes)


@pytest.mark.parametrize(
    "raw", [b"not-json", b"\xff", b"[]", b'{"schema_version":1,"schema_version":1}', b"{}"]
)
def test_invalid_duplicate_or_unknown_json_cannot_pass(tmp_path: Path, raw: bytes) -> None:
    with pytest.raises(ValueError):
        gate.verify_pytest_result(write(tmp_path, raw=raw), NODES)


@pytest.mark.parametrize("unsafe", ["file-mode", "parent-mode", "symlink", "hardlink", "suffix"])
def test_private_regular_file_boundaries_are_preserved(tmp_path: Path, unsafe: str) -> None:
    path = write(tmp_path, report())
    if unsafe == "file-mode":
        path.chmod(0o644)
    elif unsafe == "parent-mode":
        path.parent.chmod(0o755)
    elif unsafe == "symlink":
        linked = path.parent / "link.json"
        linked.symlink_to(path)
        path = linked
    elif unsafe == "hardlink":
        linked = path.parent / "hardlink.json"
        os.link(path, linked)
    elif unsafe == "suffix":
        renamed = path.with_name("private.env")
        path.rename(renamed)
        path = renamed
    with pytest.raises(ValueError):
        gate.verify_pytest_result(path, NODES)


def test_larger_actual_m3_scope_remains_bounded_and_does_not_export_raw_ids(tmp_path: Path) -> None:
    nodes = [
        "tests/test_gate.py::test_large[" + str(index) + "-" + "x" * 1_300_000 + "]"
        for index in range(2)
    ]
    value = report()
    value["collected"] = nodes
    value["test_cases"] = [{"nodeid": node, "outcome": "passed"} for node in nodes]
    path = write(tmp_path, value)
    assert 5_000_000 < path.stat().st_size < gate.MAX_REPORT_BYTES
    result = gate.verify_pytest_result(path, nodes)
    assert result["passed"] == 2 and len(json.dumps(result)) < 1024


def test_report_limit_is_not_disabled(tmp_path: Path) -> None:
    path = write(tmp_path, raw=b"x" * (gate.MAX_REPORT_BYTES + 1))
    with pytest.raises(ValueError, match="bounded owned"):
        gate.verify_pytest_result(path, NODES)


def test_cli_verifies_actual_collection_without_exporting_parameter_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write(tmp_path, report())
    collection = path.with_name("collection.json")
    collection.write_text(
        json.dumps({"schema_version": 1, "status": "collected_only", "collected": NODES})
    )
    collection.chmod(0o600)
    assert gate.main(["--report", str(path), "--collection", str(collection)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "software_report_verified"
    assert result["passed"] == 2 and result["required_file_count"] == 1
    assert result["full_m3_acceptance_claimed"] is False
    assert all(node not in json.dumps(result) for node in NODES)


def test_cli_cannot_treat_a_shortened_or_asserted_collection_as_the_full_scope(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write(tmp_path, report())
    collection = path.with_name("collection.json")
    collection.write_text(
        json.dumps({"schema_version": 1, "status": "collected_only", "collected": NODES[:1]})
    )
    collection.chmod(0o600)
    assert gate.main(["--report", str(path), "--collection", str(collection)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "failed"
    assert all(node not in json.dumps(result) for node in NODES)
