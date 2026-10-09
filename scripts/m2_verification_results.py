"""Fail-closed inventory and secret-free results for the final M2 gate."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

RESTORE_FILES = {
    "test_m1_backup_restore.py": "platform_restore",
    "test_m2_persistence_restore.py": "persistence_restore",
    "test_m2_business_restore.py": "business_restore",
}
HISTORICAL_DIAGNOSTIC = "test_m2_retained_persistence_cut.py"
BROWSER_HOST_FILES = {
    "test_m2_approval_delivery.py",
    "test_m2_schedule_create.py",
    "test_m2_s7_task_browser.py",
}
REQUIRED_FILES = {
    "test_m2_s8_access_scope.py",
    "test_platform_smoke.py",
    "test_migrations.py",
    "test_oidc_human_login.py",
    "test_oidc_service_identity.py",
    "test_m1_tenant_isolation.py",
    "test_m1_observability.py",
    "test_m1_backup_restore.py",
    "test_m2_task_delivery.py",
    "test_m2_migrations.py",
    "test_m2_approval_delivery.py",
    "test_m2_schedule_create.py",
    "test_m2_task_compensation.py",
    "test_m2_worker_fault.py",
    "test_m2_continue_as_new.py",
    "test_m2_worker_upgrade.py",
    "test_m2_s6_migrations.py",
    "test_m2_trace_delivery.py",
    "test_m2_fault_trace_privacy.py",
    "test_m2_worker_health.py",
    "test_m2_dispatcher_lifecycle.py",
    "test_m2_publisher_lifecycle.py",
    "test_m2_sdk_runtime_fatal.py",
    "test_m2_persistence_restore.py",
    "test_m2_business_restore.py",
    "test_m2_s7_task_browser.py",
}


def integration_groups(root: Path) -> dict[str, tuple[str, ...]]:
    directory = root / "tests/integration"
    files = {path.name for path in directory.glob("test_*.py") if path.is_file()}
    missing = sorted(REQUIRED_FILES - files)
    if missing:
        raise RuntimeError("M2 gate is missing mandatory integration files: " + ", ".join(missing))
    groups: dict[str, list[str]] = {"platform": [], "execution": [], "execution_browser": []}
    for name in sorted(files):
        if name == HISTORICAL_DIAGNOSTIC:
            # Fixed original failed cut, not a new-clone acceptance fixture.
            continue
        group = RESTORE_FILES.get(
            name,
            "execution_browser"
            if name in BROWSER_HOST_FILES
            else "execution"
            if name.startswith("test_m2_")
            else "platform",
        )
        groups.setdefault(group, []).append(f"tests/integration/{name}")
    # The legacy M2 migration roundtrip intentionally downgrades gridcrew_test.
    # Run it before any M2 case can leave protected native Worker build facts.
    groups["execution"].sort(
        key=lambda path: (path != "tests/integration/test_m2_migrations.py", path)
    )
    return {group: tuple(paths) for group, paths in groups.items()}


def pytest_result(path: Path, required_files: Sequence[str]) -> dict[str, Any]:
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 5_000_000:
        raise RuntimeError("M2 gate requires a bounded actual JSON report")
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as error:
        raise RuntimeError("M2 gate returned an invalid JSON report") from error
    if not isinstance(report, dict) or report.get("schema_version") != 1:
        raise RuntimeError("M2 gate returned an unrecognized result schema")
    collected = report.get("collected")
    cases = report.get("test_cases")
    if (
        not isinstance(collected, list)
        or not collected
        or not all(isinstance(node, str) for node in collected)
        or len(set(collected)) != len(collected)
        or not isinstance(cases, list)
        or not all(isinstance(case, dict) and isinstance(case.get("nodeid"), str) for case in cases)
    ):
        raise RuntimeError("M2 gate requires complete nonempty collection results")
    if (
        report.get("exit_code") != 0
        or report.get("failed") != 0
        or report.get("skipped") != 0
        or report.get("unexpected") != 0
        or report.get("passed") != len(collected)
        or len(cases) != len(collected)
        or {case.get("nodeid") for case in cases} != set(collected)
        or any(case.get("outcome") != "passed" for case in cases)
    ):
        raise RuntimeError("M2 gate requires every collected case to pass with zero exceptions")
    executed_files = {node.split("::", 1)[0] for node in collected}
    missing = sorted(set(required_files) - executed_files)
    if missing:
        raise RuntimeError("M2 gate did not execute required files: " + ", ".join(missing))
    # Whitelist only identifiers/counts. Raw logs, payloads and messages remain private.
    return {
        "passed": len(cases),
        "failed": 0,
        "skipped": 0,
        "unexpected": 0,
        "exit_code": 0,
        "required_files": list(required_files),
        "test_cases": [{"nodeid": case["nodeid"], "outcome": "passed"} for case in cases],
    }


def playwright_result(path: Path, required_specs: Sequence[str]) -> dict[str, Any]:
    """Accept only actual, single-attempt browser passes for every named spec."""
    if not required_specs or len(set(required_specs)) != len(required_specs):
        raise RuntimeError("M2 browser gate requires distinct named specs")
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 5_000_000:
        raise RuntimeError("M2 browser gate requires a bounded actual JSON report")
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as error:
        raise RuntimeError("M2 browser gate returned invalid JSON") from error
    if not isinstance(report, dict):
        raise RuntimeError("M2 browser gate returned an invalid report")
    stats = report.get("stats")
    config = report.get("config")
    suites = report.get("suites")
    if (
        not isinstance(stats, dict)
        or not isinstance(config, dict)
        or not isinstance(suites, list)
        or not isinstance(report.get("errors"), list)
        or report["errors"]
        or stats.get("skipped") != 0
        or stats.get("unexpected") != 0
        or stats.get("flaky") != 0
        or config.get("forbidOnly") is not True
        or not isinstance(config.get("projects"), list)
        or not config["projects"]
        or any(
            not isinstance(project, dict) or project.get("retries") != 0
            for project in config["projects"]
        )
    ):
        raise RuntimeError("M2 browser gate returned failures, skips or unsafe settings")
    cases: list[dict[str, str]] = []

    def visit(suite: Any, inherited_file: str | None) -> None:
        if not isinstance(suite, dict):
            raise RuntimeError("M2 browser suite is malformed")
        file = suite.get("file", inherited_file)
        if file is not None and not isinstance(file, str):
            raise RuntimeError("M2 browser suite file is malformed")
        specs = suite.get("specs", [])
        children = suite.get("suites", [])
        if not isinstance(specs, list) or not isinstance(children, list):
            raise RuntimeError("M2 browser suite collection is malformed")
        for spec in specs:
            if not isinstance(spec, dict) or not isinstance(spec.get("tests"), list):
                raise RuntimeError("M2 browser spec collection is malformed")
            spec_file = spec.get("file", file)
            title = spec.get("title")
            if not isinstance(spec_file, str) or not isinstance(title, str) or not title:
                raise RuntimeError("M2 browser case is missing its source or title")
            for test in spec["tests"]:
                if (
                    not isinstance(test, dict)
                    or test.get("status") != "expected"
                    or test.get("expectedStatus") != "passed"
                    or not isinstance(test.get("results"), list)
                    or len(test["results"]) != 1
                    or not isinstance(test["results"][0], dict)
                    or test["results"][0].get("status") != "passed"
                ):
                    raise RuntimeError("M2 browser case did not pass exactly once")
                cases.append({"spec": Path(spec_file).name, "title": title, "outcome": "passed"})
        for child in children:
            visit(child, file)

    for suite in suites:
        visit(suite, None)
    if (
        not cases
        or stats.get("expected") != len(cases)
        or {item["spec"] for item in cases} != set(required_specs)
        or len({(item["spec"], item["title"]) for item in cases}) != len(cases)
    ):
        raise RuntimeError("M2 browser gate did not execute every required case")
    return {
        "passed": len(cases),
        "skipped": 0,
        "unexpected": 0,
        "flaky": 0,
        "required_specs": list(required_specs),
        "test_cases": cases,
    }
