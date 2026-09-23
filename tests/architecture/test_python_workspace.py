"""Executable guarantees for the root Python workspace environment."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
MEMBER_GLOBS = (
    "apps/api",
    "workers/agent",
    "workers/tool",
    "workers/artifact",
    "workers/event_publisher",
    "workers/dispatcher",
    "packages/py/*",
)


def load_pyproject(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def workspace_project_names() -> set[str]:
    members: set[Path] = set()
    for pattern in MEMBER_GLOBS:
        members.update(path for path in ROOT.glob(pattern) if (path / "pyproject.toml").is_file())
    return {load_pyproject(path / "pyproject.toml")["project"]["name"] for path in members}


def test_root_sync_installs_every_workspace_member() -> None:
    root_project = load_pyproject(ROOT / "pyproject.toml")
    expected = workspace_project_names()
    dependencies = set(root_project["project"]["dependencies"])
    sources = root_project["tool"]["uv"]["sources"]

    assert dependencies == expected
    assert set(sources) == expected
    assert all(source == {"workspace": True} for source in sources.values())


def test_local_license_gate_runs_inside_the_locked_environment() -> None:
    runner = (ROOT / "scripts/gridcrew.py").read_text(encoding="utf-8")

    assert '["uv", "run", "python", "scripts/license_gate.py"]' in runner
    assert '[sys.executable, "scripts/license_gate.py"]' not in runner


def test_m1_verification_is_a_first_class_workspace_command() -> None:
    runner = (ROOT / "scripts/gridcrew.py").read_text(encoding="utf-8")
    verifier = (ROOT / "scripts/verify_m1.py").read_text(encoding="utf-8")

    assert '"verify-m1": verify_m1' in runner
    assert "scripts.pytest_no_skip" in verifier
    assert verifier.count('"pytest",') == 2
    assert "test_m1_backup_restore.py" in verifier
    assert "m1-restored-environment.spec.ts" in verifier
