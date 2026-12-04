"""Real nested pytest failures remain readable even when a later case is interrupted."""

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from scripts.m3_s7_python_gate import MAX_DIAGNOSTIC_BYTES, FailureDiagnostics

ROOT = Path(__file__).resolve().parents[1]


def nested_command(directory: Path, body: str) -> tuple[list[str], dict[str, str]]:
    probe = directory / "test_diagnostic_probe.py"
    probe.write_text(body)
    program = (
        "from pathlib import Path; import pytest; "
        "from scripts.m3_s7_python_gate import FailureDiagnostics; "
        "raise SystemExit(pytest.main(['-q','--tb=short','-p','pytest_asyncio.plugin',"
        f"{str(probe)!r}],plugins=[FailureDiagnostics(Path({str(directory / 'failures')!r}))]))"
    )
    environment = dict(os.environ)
    environment.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTEST_ADDOPTS="", PYTEST_PLUGINS="")
    return [sys.executable, "-c", program], environment


@pytest.mark.parametrize("phase", ["setup", "call", "teardown"])
def test_original_failure_and_phase_are_saved_without_changing_result(
    tmp_path: Path, phase: str
) -> None:
    body = (
        "import pytest\n@pytest.fixture\ndef prepared():\n"
        + ("    raise RuntimeError('synthetic_setup_root_cause')\n" if phase == "setup" else "")
        + "    yield\n"
        + (
            "    raise RuntimeError('synthetic_teardown_root_cause')\n"
            if phase == "teardown"
            else ""
        )
        + "def test_probe(prepared):\n"
        + (
            "    raise RuntimeError('synthetic_call_root_cause')\n"
            if phase == "call"
            else "    pass\n"
        )
    )
    command, environment = nested_command(tmp_path, body)
    result = subprocess.run(  # noqa: S603 - fixed interpreter and test-owned probe source.
        command, cwd=ROOT, env=environment, capture_output=True, timeout=20, check=False
    )
    assert result.returncode == 1
    files = list((tmp_path / "failures").glob("*.json"))
    assert len(files) == 1 and files[0].stat().st_mode & 0o777 == 0o600
    data = json.loads(files[0].read_text())
    assert data["phase"] == phase and data["outcome"] == "failed"
    assert f"synthetic_{phase}_root_cause" in data["reason_head"]
    assert data["acceptance_evidence"] is False and not data["truncated"]
    assert data["longrepr_sha256"] == hashlib.sha256(data["reason_head"].encode()).hexdigest()


def test_completed_failure_is_preserved_before_a_later_interruption(tmp_path: Path) -> None:
    marker = tmp_path / "later-case-started"
    body = (
        "from pathlib import Path\nimport time\n"
        "def test_first():\n    raise RuntimeError('original_failure_before_timeout')\n"
        f"def test_later():\n    Path({str(marker)!r}).touch()\n    time.sleep(30)\n"
    )
    command, environment = nested_command(tmp_path, body)
    with (tmp_path / "child.log").open("wb") as log:
        process = subprocess.Popen(  # noqa: S603 - fixed interpreter and test-owned probe source.
            command, cwd=ROOT, env=environment, stdout=log, stderr=log
        )
        try:
            deadline = time.monotonic() + 15
            while not marker.exists() and time.monotonic() < deadline and process.poll() is None:
                time.sleep(0.05)
            assert marker.exists() and process.poll() is None
            files = list((tmp_path / "failures").glob("*.json"))
            assert len(files) == 1
            original = files[0].read_bytes()
        finally:
            process.terminate()  # Only this test's explicitly created child process.
            process.wait(timeout=5)
    assert process.returncode != 0 and files[0].read_bytes() == original
    assert "original_failure_before_timeout" in json.loads(original)["reason_head"]


def test_long_reason_is_bounded_and_keeps_original_checksum(tmp_path: Path) -> None:
    text = "head" + "中" * MAX_DIAGNOSTIC_BYTES + "tail-root-cause"
    report: Any = type(
        "Report",
        (),
        {
            "failed": True,
            "longreprtext": text,
            "nodeid": "test_probe.py::test_long",
            "when": "setup",
            "outcome": "failed",
        },
    )()
    diagnostics = FailureDiagnostics(tmp_path / "failures")
    diagnostics.pytest_runtest_logreport(report)
    data = json.loads(next((tmp_path / "failures").glob("*.json")).read_text())
    assert data["truncated"] and data["reason_head"].startswith("head")
    assert data["reason_tail"].endswith("tail-root-cause")
    assert data["longrepr_sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert len((data["reason_head"] + data["reason_tail"]).encode()) <= MAX_DIAGNOSTIC_BYTES + 6
