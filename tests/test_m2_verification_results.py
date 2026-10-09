"""Required final gate coverage cannot disappear behind a green process exit."""

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.m2_verification_results import (
    REQUIRED_FILES,
    integration_groups,
    playwright_result,
    pytest_result,
)


def test_all_current_integration_files_are_assigned_except_fixed_historical_cut() -> None:
    root = Path(__file__).resolve().parents[1]
    groups = integration_groups(root)
    assigned = {Path(path).name for paths in groups.values() for path in paths}
    discovered = {path.name for path in (root / "tests/integration").glob("test_*.py")}
    assert assigned == discovered - {"test_m2_retained_persistence_cut.py"}
    assert len(assigned) == sum(len(paths) for paths in groups.values())
    assert set(groups) == {
        "platform",
        "execution",
        "execution_browser",
        "platform_restore",
        "persistence_restore",
        "business_restore",
    }
    assert {Path(path).name for path in groups["execution_browser"]} == {
        "test_m2_approval_delivery.py",
        "test_m2_schedule_create.py",
        "test_m2_s7_task_browser.py",
    }
    assert groups["execution"][0] == "tests/integration/test_m2_migrations.py"
    assert "test_m2_migrations.py" in REQUIRED_FILES
    assert "test_m2_s8_access_scope.py" in REQUIRED_FILES


def test_missing_required_file_fails_before_verification(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="missing mandatory"):
        integration_groups(tmp_path)
    assert "test_m2_business_restore.py" in REQUIRED_FILES


def complete_report() -> dict[str, Any]:
    node = "tests/integration/test_m2_task_delivery.py::actual"
    return {
        "schema_version": 1,
        "collected": [node],
        "test_cases": [{"nodeid": node, "outcome": "passed"}],
        "passed": 1,
        "failed": 0,
        "skipped": 0,
        "unexpected": 0,
        "exit_code": 0,
        "private_log": "private-body-marker",
    }


def test_actual_report_requires_each_file_and_omits_private_output(tmp_path: Path) -> None:
    path = tmp_path / "actual.json"
    path.write_text(json.dumps(complete_report()))
    result = pytest_result(path, ["tests/integration/test_m2_task_delivery.py"])
    assert result["passed"] == 1 and "private-body-marker" not in str(result)
    with pytest.raises(RuntimeError, match="did not execute required"):
        pytest_result(path, ["tests/integration/test_m2_business_restore.py"])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("schema_version", 2),
        ("collected", []),
        ("collected", ["dup", "dup"]),
        ("test_cases", []),
        ("passed", 0),
        ("failed", 1),
        ("skipped", 1),
        ("unexpected", 1),
        ("exit_code", 1),
    ],
)
def test_invalid_empty_or_nonpassing_report_is_rejected(
    tmp_path: Path, field: str, value: Any
) -> None:
    path = tmp_path / "actual.json"
    with pytest.raises(RuntimeError, match="bounded actual"):
        pytest_result(path, [])
    report = complete_report()
    report[field] = value
    path.write_text(json.dumps(report))
    with pytest.raises(RuntimeError):
        pytest_result(path, [])


def test_invalid_json_and_unexecuted_report_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "actual.json"
    path.write_text("not JSON")
    with pytest.raises(RuntimeError, match="invalid JSON"):
        pytest_result(path, [])
    report = complete_report()
    report["test_cases"][0]["outcome"] = "skipped"
    path.write_text(json.dumps(report))
    with pytest.raises(RuntimeError, match="every collected"):
        pytest_result(path, [])


def browser_report() -> dict[str, Any]:
    return {
        "config": {"forbidOnly": True, "projects": [{"retries": 0}]},
        "errors": [],
        "stats": {"expected": 1, "skipped": 0, "unexpected": 0, "flaky": 0},
        "suites": [
            {
                "file": "tests/e2e/m1-login.spec.ts",
                "specs": [
                    {
                        "title": "real OIDC login",
                        "tests": [
                            {
                                "status": "expected",
                                "expectedStatus": "passed",
                                "results": [{"status": "passed"}],
                            }
                        ],
                    }
                ],
            }
        ],
    }


def test_browser_report_requires_real_single_attempt_and_named_spec(tmp_path: Path) -> None:
    path = tmp_path / "browser.json"
    path.write_text(json.dumps(browser_report()))
    result = playwright_result(path, ["m1-login.spec.ts"])
    assert result["passed"] == 1 and result["required_specs"] == ["m1-login.spec.ts"]
    with pytest.raises(RuntimeError, match="every required"):
        playwright_result(path, ["m2-s3-approval.spec.ts"])


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("config", "forbidOnly"), False),
        (("config", "projects"), [{"retries": 1}]),
        (("stats", "skipped"), 1),
        (("stats", "unexpected"), 1),
        (("stats", "flaky"), 1),
        (("stats", "expected"), 0),
        (("suites", 0, "specs", 0, "tests", 0, "status"), "skipped"),
        (("suites", 0, "specs", 0, "tests", 0, "results"), []),
        (("suites", 0, "specs", 0, "tests", 0, "results"), [{"status": "failed"}]),
    ],
)
def test_browser_report_rejects_skips_retries_or_incomplete_results(
    tmp_path: Path, path: tuple[str | int, ...], value: Any
) -> None:
    report = browser_report()
    node: Any = report
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    result_path = tmp_path / "browser.json"
    result_path.write_text(json.dumps(report))
    with pytest.raises(RuntimeError):
        playwright_result(result_path, ["m1-login.spec.ts"])


def test_browser_report_rejects_zero_collected_cases(tmp_path: Path) -> None:
    path = tmp_path / "browser.json"
    report = browser_report()
    report["suites"] = []
    report["stats"]["expected"] = 0
    path.write_text(json.dumps(report))
    with pytest.raises(RuntimeError, match="every required"):
        playwright_result(path, ["m1-login.spec.ts"])
