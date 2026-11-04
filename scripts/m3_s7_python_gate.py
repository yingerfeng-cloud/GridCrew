"""Execute the complete Python software selection, never full M3 acceptance.

Two real collections run in one process so module-level random parameter IDs stay
fixed. Collection never runs fixtures; result verification uses the first list,
not a list copied from the execution report. Nothing normalizes case identities.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts.m3_software_results import verify_pytest_result  # noqa: E402

SELECTION = ("-m", "not integration and not e2e")


def write_private(path: Path, value: dict[str, Any]) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


class Collection:
    def __init__(self, output: Path) -> None:
        self.output = output
        self.nodes: list[str] = []

    def pytest_collection_finish(self, session: Any) -> None:
        self.nodes = [item.nodeid for item in session.items]
        write_private(
            self.output,
            {"schema_version": 1, "status": "collected_only", "collected": self.nodes},
        )


def run(directory: Path) -> dict[str, object]:
    import pytest

    if os.environ.get("PYTEST_ADDOPTS") or os.environ.get("PYTEST_PLUGINS"):
        raise RuntimeError("software scope cannot inherit pytest selection or plugin overrides")
    if (
        directory.is_symlink()
        or not directory.is_dir()
        or directory.stat().st_mode & 0o077
        or any(directory.iterdir())
    ):
        raise RuntimeError("Python software gate requires a fresh private directory")
    collector = Collection(directory / "collection.json")
    common = [*SELECTION, "-q", "-p", "pytest_asyncio.plugin"]
    if pytest.main([*common, "--collect-only"], plugins=[collector]) != 0:
        raise RuntimeError("independent Python collection failed")
    if not collector.nodes or len(set(collector.nodes)) != len(collector.nodes):
        raise RuntimeError("independent Python collection is empty or duplicated")
    report = directory / "python-results.json"
    exit_code = pytest.main(
        [
            *common,
            "--tb=short",
            "--show-capture=no",
            "-p",
            "scripts.pytest_no_skip",
            "-p",
            "scripts.pytest_m2_results",
            "--m2-result-file",
            str(report),
            "--basetemp",
            str(directory / "pytest"),
        ]
    )
    if exit_code != 0:
        raise RuntimeError("actual Python execution failed; original report is retained")
    summary = verify_pytest_result(report, collector.nodes)
    write_private(directory / "summary.json", summary)
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args(argv)
    os.chdir(ROOT)
    try:
        run(arguments.output)
    except Exception as error:
        print(f"Python software gate failed ({type(error).__name__})", file=sys.stderr)
        return 1
    print("Actual complete Python software selection passed; full S7 remains separate.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
