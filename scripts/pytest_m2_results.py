"""Record actual collection/outcomes; fail skips, xfail, xpass or incomplete cases."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

_collected: list[str] = []
_reports: dict[str, list[tuple[str, str, bool]]] = {}


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--m2-result-file", type=Path)


def pytest_sessionstart(session: pytest.Session) -> None:
    _collected.clear()
    _reports.clear()
    path = session.config.getoption("m2_result_file")
    if (
        not isinstance(path, Path)
        or path.exists()
        or path.is_symlink()
        or not path.parent.is_dir()
        or path.parent.stat().st_mode & 0o077
    ):
        raise pytest.UsageError("M2 results require a new file in a private 0700 directory")


def pytest_collection_finish(session: pytest.Session) -> None:
    _collected.extend(item.nodeid for item in session.items)


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    _reports.setdefault(report.nodeid, []).append(
        (report.when, report.outcome, hasattr(report, "wasxfail"))
    )


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    cases = []
    failed = skipped = unexpected = 0
    for node in _collected:
        reports = _reports.get(node, [])
        skipped_case = any(outcome == "skipped" for _, outcome, _ in reports)
        unexpected_case = any(xfail for _, _, xfail in reports)
        passing = (
            len(reports) == 3
            and {when for when, _, _ in reports} == {"setup", "call", "teardown"}
            and all(outcome == "passed" and not xfail for _, outcome, xfail in reports)
        )
        outcome = "passed" if passing else "skipped" if skipped_case else "failed"
        failed += not passing and not skipped_case
        skipped += skipped_case
        unexpected += unexpected_case
        cases.append({"nodeid": node, "outcome": outcome})
    if failed or skipped or unexpected or not _collected:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
    path: Path = session.config.getoption("m2_result_file")
    result = {
        "schema_version": 1,
        "collected": _collected,
        "test_cases": cases,
        "passed": sum(case["outcome"] == "passed" for case in cases),
        "failed": failed,
        "skipped": skipped,
        "unexpected": unexpected,
        "exit_code": int(session.exitstatus),
    }
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
