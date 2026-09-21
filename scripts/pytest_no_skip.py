"""Pytest plugin that turns every skipped verification test into a failure."""

from __future__ import annotations

from typing import Any

import pytest


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    reporter: Any = session.config.pluginmanager.get_plugin("terminalreporter")
    skipped = [] if reporter is None else reporter.stats.get("skipped", [])
    if skipped:
        reporter.write_sep("=", f"M1 verification forbids skips: {len(skipped)} skipped")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
