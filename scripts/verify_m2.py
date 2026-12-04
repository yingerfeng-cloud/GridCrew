"""S7 unified implementation gate; never independent S8 or an M3 authorization.

An uncommitted working tree is captured only in a private repository, then
independently cloned and installed from locks. Primary HEAD/index are not changed.
All mandatory source, restoration, browser and resource gates must actually pass.
Failures retain exact new resources and private media; no blanket cleanup/retry.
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
    working_snapshot,
)
from scripts.m2_verification_core import required_source_groups, source_core  # noqa: E402
from scripts.m2_verification_restore import (  # noqa: E402
    RESTORED_BROWSER_SPEC,
    execution_restore,
    platform_restore,
    write_private_json,
)
from scripts.m2_verification_results import pytest_result  # noqa: E402
from scripts.m2_verification_resume import resume_attempt  # noqa: E402
from scripts.m2_verification_runner import (  # noqa: E402
    SourceStack,
    docker_resource_inventory,
    verify_preexisting_resources,
)

BROWSER_FILES = {
    "health.spec.ts",
    "m1-login.spec.ts",
    "m1-platform.spec.ts",
    "m1-restored-environment.spec.ts",
    "m2-s3-approval.spec.ts",
    "m2-s4-schedule.spec.ts",
    "m2-s7-task-create.spec.ts",
    "m2-s7-task-result.spec.ts",
    "m2-s7-task-cancel.spec.ts",
    RESTORED_BROWSER_SPEC,
}
GATES = {
    "quality",
    "source",
    "platform_restore",
    "persistence_restore",
    "business_restore",
    "resources",
}


def readable_report(directory: Path, report: dict[str, Any]) -> None:
    """Human-readable receipt derives only from the same actual machine result."""
    gates = report["gates"]
    source = gates["source"]
    counts = {
        "Python software": gates["quality"]["passed"],
        "Platform integration": source["platform"]["passed"],
        "M2 execution integration": source["execution"]["passed"],
        "M2 browser-host integration": source["execution_browser"]["passed"],
        "Platform source browser": source["platform_browser"]["passed"],
        "Platform restore": gates["platform_restore"]["pytest"]["passed"],
        "Platform restored browser": gates["platform_restore"]["browser"]["passed"],
        "Temporal persistence restore": gates["persistence_restore"]["pytest"]["passed"],
        "Original business task restore": gates["business_restore"]["pytest"]["passed"],
        "Original restored task browser": gates["business_restore"]["browser"]["passed"],
    }
    rows = [
        "# M2 S7 implementation gate receipt",
        "",
        f"Verification commit: `{report['verification_commit']}`.",
        "This private snapshot is not the frozen candidate. Primary S7 commit is still pending.",
        "S8 independent acceptance and M3 were not executed. Remote CI was not run.",
        "",
        "Every registered source/restore/browser gate passed without skips or unexpected results.",
        "Restored-browser scope: reads the original Tasks after HTTP/SDK recovery; "
        "does not claim browser-driven recovery.",
        "",
        "| Actual gate | Passed cases |",
        "| --- | ---: |",
        *(f"| {name} | {count} |" for name, count in counts.items()),
        "",
        f"Total measured gate seconds: {report['seconds']}.",
        "New project resources were removed. Complete after inventory equals before inventory.",
        "Full case IDs, original Task/Run references, source/lock/log hashes and command timings "
        "are in implementation-results.json; private media are retained for the S8 reviewer.",
        "",
        "| Command label | Exit | Seconds |",
        "| --- | ---: | ---: |",
        *(
            f"| {row['label']} | {row['exit_code']} | {row['seconds']} |"
            for row in report["commands"]
        ),
        "",
    ]
    descriptor = os.open(
        directory / "implementation-report.md", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
    )
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write("\n".join(rows))


def require_inventory(root: Path) -> None:
    groups = required_source_groups(root)
    for name in ("platform_restore", "persistence_restore", "business_restore"):
        if len(groups.get(name, ())) != 1:
            raise RuntimeError("M2 unified gate requires every registered restoration test")
    actual = {path.name for path in (root / "tests/e2e").glob("*.spec.ts")}
    if actual != BROWSER_FILES:
        raise RuntimeError("M2 unified gate browser inventory differs from complete registration")


def installed_gate(directory: Path) -> dict[str, Any]:
    if directory.is_symlink() or directory.stat().st_mode & 0o077:
        raise RuntimeError("installed gate requires private verification media")
    metadata = json.loads((directory / "installed-stage.json").read_text())
    if (
        Path(metadata["checkout"]).resolve() != ROOT
        or Path(sys.prefix).resolve() != ROOT / ".venv"
        or committed_head(ROOT) != metadata["head"]
        or source_inventory(ROOT) != metadata["files"]
        or {row["label"] for row in metadata["install_results"]}
        != {"fresh-git-clone", "fresh-pnpm-install", "fresh-uv-sync"}
        or any(row["exit_code"] != 0 or row["timed_out"] for row in metadata["install_results"])
    ):
        raise RuntimeError(
            "installed gate requires exact independently cloned and installed source"
        )
    for row in metadata["install_results"]:
        log = Path(metadata["install_directory"]) / row["private_log_name"]
        if (
            log.is_symlink()
            or not log.is_file()
            or hashlib.sha256(log.read_bytes()).hexdigest() != row["private_log_sha256"]
        ):
            raise RuntimeError("installed gate install receipt does not match actual log bytes")
    require_inventory(ROOT)
    environment = pinned_environment(ROOT)
    # Inventory before any Docker creation/build/start. No preserved stack is changed.
    continuation = metadata.get("resume_owned_attempt")
    if continuation:
        media = directory / "continued-source-media"
        media.mkdir(mode=0o700)
        stack, before, receipt = resume_attempt(Path(continuation), ROOT, media)
        write_private_json(directory / "continuation-checks.json", receipt)
    else:
        before = docker_resource_inventory()
        stack = SourceStack()
    write_private_json(directory / "resources-before.json", before)
    write_private_json(
        directory / "owned-source.json",
        {
            "project": stack.project,
            "private_directory": str(stack.directory),
        },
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
        quality_result = stack.directory / "quality.json"
        stack.run(
            "quality",
            [sys.executable, "scripts/gridcrew.py", "check"],
            environment={
                **environment,
                "PYTEST_ADDOPTS": (
                    "-p scripts.pytest_no_skip -p scripts.pytest_m2_results "
                    f"--m2-result-file {quality_result}"
                ),
            },
        )
        gates["quality"] = pytest_result(quality_result, ())
        gates["source"] = (
            source_core(stack, prerequisites_ready=True) if continuation else source_core(stack)
        )
        gates["platform_restore"] = platform_restore(stack, environment)
        gates["persistence_restore"] = execution_restore(stack, "persistence", environment)
        gates["business_restore"] = execution_restore(stack, "business", environment)
        verify_preexisting_resources(before)
        gates["resources"] = {
            "before_counts": {kind: len(items) for kind, items in before.items()},
            "after_equals_before": True,
            "new_project_resources_remaining": 0,
        }
        if set(gates) != GATES or source_inventory(ROOT) != metadata["files"]:
            raise RuntimeError("M2 final gate is incomplete or verification source changed")
        report = {
            "schema_version": 1,
            "s7_implementation_gate_passed": True,
            "verification_commit": metadata["head"],
            "candidate_commit": None,
            "source_head": metadata["source_head"],
            "seconds": round(time.monotonic() - started, 3),
            "locked_files": {
                name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                for name in ("pnpm-lock.yaml", "uv.lock")
            },
            "gates": gates,
            "commands": stack.results,
            "remote_ci": "not_run",
            "s8_independent_acceptance": "not_run",
            "m3": "not_started",
        }
        write_private_json(directory / "implementation-results.json", report)
        readable_report(directory, report)
        return report
    except Exception as error:
        write_private_json(
            directory / "failed-stage.json",
            {
                "s7_implementation_gate_passed": False,
                "candidate_commit": None,
                "completed_gates": list(gates),
                "error_type": type(error).__name__,
                "commands": stack.results,
                "owned_source": stack.project,
                "private_source_directory": str(stack.directory),
                "seconds": round(time.monotonic() - started, 3),
                "resources_retained": True,
            },
        )
        raise


def verify(source: Path = ROOT, *, resume_owned_attempt: Path | None = None) -> Path:
    environment = pinned_environment(source)
    require_inventory(source)
    directory = Path(tempfile.mkdtemp(prefix="gridcrew-m2-acceptance-"))
    directory.chmod(0o700)
    snapshot_directory = directory / "snapshot"
    snapshot_directory.mkdir(mode=0o700)
    print(f"M2 unified gate private media: {directory}", flush=True)
    snapshot = working_snapshot(source, snapshot_directory, environment)
    write_private_json(directory / "working-snapshot.json", snapshot)
    clone = FreshClone(Path(snapshot["repository"]))
    try:
        head = clone.prepare(environment)
        write_private_json(
            directory / "installed-stage.json",
            {
                "head": head,
                "source_head": snapshot["source_head"],
                "checkout": str(clone.checkout),
                "files": snapshot["files"],
                "install_results": clone.results,
                "install_directory": str(clone.directory),
                "resume_owned_attempt": str(resume_owned_attempt) if resume_owned_attempt else None,
            },
        )
        print(
            "M2 locked fresh install passed; running complete source and restore gates", flush=True
        )
        clone.run(
            "unified-implementation",
            [
                str(clone.checkout / ".venv/bin/python"),
                "scripts/verify_m2.py",
                "--installed-stage",
                str(directory),
            ],
            cwd=clone.checkout,
            environment=environment,
            timeout_seconds=10800,
        )
        if source_inventory(source) != snapshot["files"]:
            raise RuntimeError("primary working tree changed while the private snapshot was tested")
        report = json.loads((directory / "implementation-results.json").read_text())
        if report.get("s7_implementation_gate_passed") is not True:
            raise RuntimeError("M2 installed stage did not prove the complete implementation gate")
        write_private_json(
            directory / "fresh-clone-results.json",
            {
                "verification_commit": head,
                "candidate_commit": None,
                "results": clone.results,
                "primary_source_matches_verified_files": True,
                "primary_repository_modified": False,
            },
        )
        return directory
    except Exception:
        write_private_json(
            directory / "fresh-clone-failure.json",
            {
                "s7_implementation_gate_passed": False,
                "candidate_commit": None,
                "private_clone_directory": str(clone.directory),
                "results": clone.results,
            },
        )
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed-stage", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--resume-owned-attempt", type=Path)
    args = parser.parse_args()
    try:
        if args.installed_stage and args.resume_owned_attempt:
            parser.error("continuation is selected before the mandatory fresh clone")
        if args.installed_stage:
            installed_gate(args.installed_stage)
        else:
            directory = verify(resume_owned_attempt=args.resume_owned_attempt)
            print(
                f"S7 implementation gate passed; private result {directory}; candidate not frozen",
                flush=True,
            )
        return 0
    except Exception as error:
        print(
            f"M2 unified gate failed ({type(error).__name__}); "
            "evidence/resources retained; no candidate",
            file=sys.stderr,
            flush=True,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
