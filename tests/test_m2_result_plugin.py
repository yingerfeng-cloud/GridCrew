"""Actual nested software probes establish the final gate's outcome semantics."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.m2_verification_results import pytest_result


@pytest.mark.parametrize(
    ("body", "passing", "skipped", "unexpected"),
    [
        ("def test_probe():\n    assert True\n", True, 0, 0),
        ("def test_probe():\n    assert False\n", False, 0, 0),
        ("import pytest\ndef test_probe():\n    pytest.skip('software probe')\n", False, 1, 0),
        (
            "import pytest\n@pytest.mark.xfail\ndef test_probe():\n    assert False\n",
            False,
            1,
            1,
        ),
        (
            "import pytest\n@pytest.mark.xfail\ndef test_probe():\n    assert True\n",
            False,
            0,
            1,
        ),
    ],
)
def test_plugin_records_actual_outcomes_without_turning_expected_failures_green(
    tmp_path: Path, body: str, passing: bool, skipped: int, unexpected: int
) -> None:
    tmp_path.chmod(0o700)
    probe = tmp_path / "test_gate_probe.py"
    probe.write_text(body)
    result_path = tmp_path / "result.json"
    environment = dict(os.environ)
    environment["PYTEST_ADDOPTS"] = ""
    completed = subprocess.run(  # noqa: S603 - fixed interpreter/plugin and pytest-owned paths
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "scripts.pytest_m2_results",
            *(
                ["-p", "pytest_asyncio.plugin"]
                if environment.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD")
                else []
            ),
            "--m2-result-file",
            str(result_path),
            str(probe),
        ],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        check=False,
        timeout=20,
    )
    assert (completed.returncode == 0) is passing
    report = json.loads(result_path.read_text())
    assert report["skipped"] == skipped and report["unexpected"] == unexpected
    assert result_path.stat().st_mode & 0o777 == 0o600
    if passing:
        assert report["collected"][0].endswith("test_gate_probe.py::test_probe")
        collected_file = report["collected"][0].split("::", 1)[0]
        assert pytest_result(result_path, [collected_file])["passed"] == 1
    else:
        with pytest.raises(RuntimeError, match="every collected"):
            pytest_result(result_path, [])
