"""Actual M0-M3 source gates; restoration and business acceptance remain mandatory.

The legacy execution and browser fixtures retain their owned stack. M3 HTTP
fixtures run separately, and PostgreSQL fixtures use their existing exclusive
database verifier. No M3 module can fall into the old platform fixture group.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from scripts.m2_verification_core import (
    PLATFORM_BROWSER_SPECS,
    bootstrap_identity,
    execute_source_tests,
    run_isolated_files,
)
from scripts.m2_verification_results import pytest_result
from scripts.m2_verification_runner import APP_SERVICES, SourceStack
from scripts.m3_database_support import EMPTY_UPGRADE, ROOT, controlled_environment
from scripts.m3_verification_inventory import integration_groups
from scripts.prepare_m3_database_validation import prepare


def required_source_groups(root: Path) -> dict[str, tuple[str, ...]]:
    """Inventory is checked before a build, service start or database creation."""
    groups = integration_groups(root)
    for name in ("platform", "execution", "execution_browser", "m3_database", "m3_http"):
        if not groups.get(name):
            raise RuntimeError(f"M3 source gate has no required {name} files")
    for name in ("platform_restore", "persistence_restore", "business_restore"):
        if len(groups.get(name, ())) != 1:
            raise RuntimeError(f"M3 source gate requires the registered {name} fixture")
    for spec in PLATFORM_BROWSER_SPECS:
        if not (root / "tests/e2e" / spec).is_file():
            raise RuntimeError(f"M3 source gate is missing required browser spec: {spec}")
    return groups


def source_core(stack: SourceStack) -> dict[str, Any]:
    """Run complete integration routing, never infer a whole-milestone pass."""
    groups = required_source_groups(ROOT)
    stack.compose("build", *APP_SERVICES)
    stack.start_prerequisites()
    stack.compose("run", "--rm", "--no-deps", "migrate")
    stack.compose("up", "-d", "--wait", "--wait-timeout", "240")
    environment = stack.environment()
    bootstrap_identity(stack, environment)
    # This function stops only its own application pollers before SDK fixtures.
    results = execute_source_tests(stack, groups, environment)
    results["m3_http"] = run_isolated_files(stack, "m3-http", groups["m3_http"], environment)
    directory = stack.directory / "m3-database"
    prepare(ROOT, directory)
    stack.run(
        "m3-database-integration",
        [
            sys.executable,
            "-m",
            "scripts.verify_m3_database",
            "--plan",
            str(directory / "plan.json"),
            "--execute",
        ],
        environment=controlled_environment(environment),
        timeout_seconds=3600,
    )
    result_path = directory / "execution/result.json"
    if result_path.is_symlink() or not result_path.is_file():
        raise RuntimeError("M3 source gate has no actual database execution receipt")
    database = json.loads(result_path.read_text(encoding="utf-8"))
    if (
        database.get("status") != "passed"
        or database.get("owned_resources_cleaned") is not True
        or len(database.get("results", ())) != 2
        or any(
            row.get("failed") != 0
            or row.get("skipped") != 0
            or row.get("unexpected") != 0
            or not row.get("passed")
            for row in database["results"]
        )
    ):
        raise RuntimeError("M3 source gate did not complete both actual database selections")
    reports = [
        pytest_result(
            directory / "execution/empty-and-m2-upgrade.json",
            (EMPTY_UPGRADE.split("::", 1)[0],),
        ),
        pytest_result(directory / "execution/m3-database-integration.json", groups["m3_database"]),
    ]
    if reports != database["results"]:
        raise RuntimeError("M3 database summary differs from original complete case receipts")
    results["m3_database"] = database
    return results
