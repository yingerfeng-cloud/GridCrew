"""Fresh-clone engineering portion of M3 S7, including every M0-M3 fixture.

This entry runs quality, empty-source integration and restore gates. The business
plan requires one qualified version for first publication and a second qualified
version of the same employee for canary and rollback. It tracks coverage of all
four candidates separately.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts.m2_fresh_clone import (  # noqa: E402
    FreshClone,
    committed_head,
    pinned_environment,
    source_inventory,
)
from scripts.m2_verification_restore import (  # noqa: E402
    execution_restore,
    platform_restore,
    write_private_json,
)
from scripts.m2_verification_runner import (  # noqa: E402
    SourceStack,
    docker_resource_inventory,
    verify_preexisting_resources,
)
from scripts.m3_database_support import controlled_environment  # noqa: E402
from scripts.m3_verification_core import required_source_groups, source_core  # noqa: E402
from scripts.verify_m2 import BROWSER_FILES  # noqa: E402

GATES = {
    "quality",
    "source",
    "platform_restore",
    "persistence_restore",
    "business_restore",
    "resources",
}


def require_inventory(root: Path) -> None:
    required_source_groups(root)
    actual = {p.name for p in (root / "tests/e2e").glob("*.spec.ts")}
    if actual != BROWSER_FILES:
        raise RuntimeError("M3 engineering browser inventory needs explicit fixture routing")


def new_stack() -> SourceStack:
    """Resolve macOS /var aliases before strict owned-output path validation."""
    stack = SourceStack()
    stack.directory = stack.directory.resolve(strict=True)
    stack.env_file = stack.env_file.resolve(strict=True)
    if stack.env_file.parent != stack.directory:
        raise RuntimeError("M3 engineering configuration is outside its owned directory")
    return stack


def installed_metadata(directory: Path) -> dict[str, Any]:
    if directory.is_symlink() or not directory.is_dir() or directory.stat().st_mode & 0o077:
        raise RuntimeError("M3 engineering requires private verification media")
    metadata = json.loads((directory / "installed-stage.json").read_text())
    if not isinstance(metadata, dict):
        raise RuntimeError("M3 engineering install metadata must be an object")
    if (
        Path(metadata["checkout"]).resolve() != ROOT
        or Path(sys.prefix).resolve() != ROOT / ".venv"
        or committed_head(ROOT) != metadata["head"]
        or source_inventory(ROOT) != metadata["files"]
        or {row["label"] for row in metadata["install_results"]}
        != {"fresh-git-clone", "fresh-pnpm-install", "fresh-uv-sync"}
        or any(row["exit_code"] != 0 or row["timed_out"] for row in metadata["install_results"])
    ):
        raise RuntimeError("M3 engineering requires exact cloned and locked-installed source")
    for row in metadata["install_results"]:
        log = Path(metadata["install_directory"]) / row["private_log_name"]
        if (
            log.is_symlink()
            or hashlib.sha256(log.read_bytes()).hexdigest() != row["private_log_sha256"]
        ):
            raise RuntimeError("M3 engineering install receipt differs from actual log bytes")
    require_inventory(ROOT)
    return metadata


def quality(stack: SourceStack, environment: dict[str, str]) -> dict[str, Any]:
    for label, command in (
        ("frontend-quality", ["pnpm", "check"]),
        ("python-format", [sys.executable, "-m", "ruff", "format", "--check", "."]),
        ("python-lint", [sys.executable, "-m", "ruff", "check", "."]),
        ("python-typecheck", [sys.executable, "-m", "mypy", "."]),
        ("secrets", [sys.executable, "scripts/security_scan.py"]),
        ("licenses", [sys.executable, "scripts/license_gate.py"]),
        (
            "baseline",
            [
                sys.executable,
                "scripts/verify_project_baseline.py",
                "--strict",
                "--check-git",
                "--check-docx",
                "--check-prototype",
                "--check-archive",
            ],
        ),
    ):
        stack.run(label, command, environment=environment)
    output = stack.directory / "python-software"
    stack.run(
        "python-software",
        [
            sys.executable,
            "-m",
            "scripts.m3_s7_python_shards",
            "--output",
            str(output),
            "--shards",
            "4",
        ],
        environment=environment,
        timeout_seconds=10800,
    )
    summary = json.loads((output / "summary.json").read_text())
    if not isinstance(summary, dict):
        raise RuntimeError("M3 engineering software receipt must be an object")
    if (
        summary.get("status") != "complete_Python_software_selection_passed"
        or summary.get("failed") != 0
        or summary.get("skipped") != 0
        or summary.get("unexpected") != 0
        or summary.get("actual_passed") != summary.get("parent_collected")
        or not summary.get("actual_passed")
    ):
        raise RuntimeError("M3 engineering software did not complete its exact collection")
    return summary


def installed_gate(directory: Path) -> dict[str, Any]:
    metadata = installed_metadata(directory)
    environment = pinned_environment(ROOT)
    before = docker_resource_inventory()
    stack = new_stack()
    write_private_json(directory / "resources-before.json", before)
    write_private_json(
        directory / "owned-source.json",
        {"project": stack.project, "private_directory": str(stack.directory)},
    )
    gates: dict[str, Any] = {}
    started = time.monotonic()
    try:
        stack.run(
            "temporal-test-server-prerequisite",
            [sys.executable, "scripts/prepare_temporal_test_server.py"],
            environment=environment,
            timeout_seconds=180,
        )
        gates["quality"] = quality(stack, environment)
        gates["source"] = source_core(stack)
        gates["platform_restore"] = platform_restore(stack, environment)
        gates["persistence_restore"] = execution_restore(stack, "persistence", environment)
        gates["business_restore"] = execution_restore(stack, "business", environment)
        verify_preexisting_resources(before)
        gates["resources"] = {"after_equals_before": True, "new_project_resources_remaining": 0}
        if set(gates) != GATES or source_inventory(ROOT) != metadata["files"]:
            raise RuntimeError("M3 engineering gates are incomplete or source changed")
        report = {
            "schema_version": 1,
            "m0_m3_engineering_gate_passed": True,
            "s7_implementation_gate_passed": False,
            "full_M3_acceptance": False,
            "verification_commit": metadata["head"],
            "source_head": metadata["source_head"],
            "gates": gates,
            "commands": stack.results,
            "seconds": round(time.monotonic() - started, 3),
            "remaining_business_gates": [
                "qualified_candidate_for_first_publication",
                "M3_browser_publication",
                "second_qualified_version_for_canary_and_rollback",
                "M3_business_recovery",
                "24_item_conjunction",
            ],
            "business_acceptance_plan": "docs/tasks/GridCrew_M3_真实验收最小执行方案.md",
            "four_candidate_coverage": {"target_case_runs": 720, "status": "not_assessed"},
            "remote_ci": "not_run",
            "s8_independent_acceptance": "not_run",
        }
        write_private_json(directory / "engineering-results.json", report)
        return report
    except Exception as error:
        write_private_json(
            directory / "failed-stage.json",
            {
                "m0_m3_engineering_gate_passed": False,
                "completed_gates": list(gates),
                "error_type": type(error).__name__,
                "commands": stack.results,
                "owned_source": stack.project,
                "private_source_directory": str(stack.directory),
                "resources_retained": True,
                "automatic_retry": False,
            },
        )
        raise


def verify(source: Path = ROOT) -> Path:
    environment = pinned_environment(source)
    require_inventory(source)
    head = committed_head(source)
    files = source_inventory(source)
    directory = Path(tempfile.mkdtemp(prefix="gridcrew-m3-engineering-"))
    directory.chmod(0o700)
    print(f"M3 engineering private media: {directory}", flush=True)
    clone = FreshClone(source)
    try:
        if clone.prepare(environment) != head:
            raise RuntimeError("M3 engineering fresh clone source changed")
        write_private_json(
            directory / "installed-stage.json",
            {
                "head": head,
                "source_head": head,
                "checkout": str(clone.checkout),
                "files": files,
                "install_results": clone.results,
                "install_directory": str(clone.directory),
            },
        )
        clone.run(
            "m3-engineering",
            [
                str(clone.checkout / ".venv/bin/python"),
                "-m",
                "scripts.verify_m3_engineering",
                "--installed-stage",
                str(directory),
            ],
            cwd=clone.checkout,
            environment=environment,
            timeout_seconds=21600,
        )
        if committed_head(source) != head or source_inventory(source) != files:
            raise RuntimeError("M3 engineering primary source changed during verification")
        report = json.loads((directory / "engineering-results.json").read_text())
        if report.get("m0_m3_engineering_gate_passed") is not True:
            raise RuntimeError("M3 engineering installed gate did not complete")
        write_private_json(
            directory / "fresh-clone-results.json",
            {
                "verification_commit": head,
                "results": clone.results,
                "source_matches_verified_files": True,
                "full_M3_acceptance": False,
            },
        )
        return directory
    except Exception:
        write_private_json(
            directory / "fresh-clone-failure.json",
            {
                "m0_m3_engineering_gate_passed": False,
                "private_clone_directory": str(clone.directory),
                "results": clone.results,
                "automatic_retry": False,
            },
        )
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed-stage", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    safe = controlled_environment(os.environ)
    for key in ("COREPACK_HOME", "UV_CACHE_DIR"):
        if key in os.environ:
            path = Path(os.environ[key])
            if not path.is_absolute() or not path.is_dir():
                parser.error(f"{key} must reference an existing absolute tool cache")
            safe[key] = str(path)
    os.environ.clear()
    os.environ.update(safe)
    try:
        if args.installed_stage:
            installed_gate(args.installed_stage)
        else:
            directory = verify()
            print(
                f"M0-M3 engineering gates passed: {directory}; full M3 remains separate", flush=True
            )
        return 0
    except Exception as error:
        print(
            f"M3 engineering failed ({type(error).__name__}); original evidence retained",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
