"""Unified inventory is complete before resources or installs are started."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from scripts import verify_m2
from scripts.m2_verification_results import REQUIRED_FILES


def registered_tree(tmp_path: Path) -> None:
    for name in REQUIRED_FILES:
        path = tmp_path / "tests/integration" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    for name in verify_m2.BROWSER_FILES:
        path = tmp_path / "tests/e2e" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


def test_unified_inventory_requires_all_restorations_and_browser_specs(tmp_path: Path) -> None:
    registered_tree(tmp_path)
    verify_m2.require_inventory(tmp_path)


@pytest.mark.parametrize(
    "missing",
    [
        "tests/integration/test_m1_backup_restore.py",
        "tests/integration/test_m2_persistence_restore.py",
        "tests/integration/test_m2_business_restore.py",
        "tests/e2e/m1-restored-environment.spec.ts",
        "tests/e2e/m2-s7-restored-task.spec.ts",
    ],
)
def test_unified_gate_refuses_missing_restore_coverage_before_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    registered_tree(tmp_path)
    (tmp_path / missing).unlink()
    monkeypatch.setattr(verify_m2, "pinned_environment", lambda _: {})
    monkeypatch.setattr(verify_m2, "working_snapshot", lambda *_: pytest.fail("must not snapshot"))
    with pytest.raises(RuntimeError):
        verify_m2.verify(tmp_path)


def test_unregistered_browser_file_cannot_be_silently_omitted(tmp_path: Path) -> None:
    registered_tree(tmp_path)
    (tmp_path / "tests/e2e/unregistered.spec.ts").touch()
    with pytest.raises(RuntimeError, match="complete registration"):
        verify_m2.require_inventory(tmp_path)


@pytest.mark.parametrize("failure", [None, "platform_restore", "persistence", "business"])
def test_installed_pipeline_requires_every_restore_before_resource_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    registered_tree(checkout)
    for name in ("uv.lock", "pnpm-lock.yaml"):
        (checkout / name).write_text("locked test input\n")
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    rows = []
    for name in ("fresh-git-clone", "fresh-pnpm-install", "fresh-uv-sync"):
        log = private / f"{name}.log"
        log.write_bytes(b"unit orchestration fixture\n")
        rows.append(
            {
                "label": name,
                "exit_code": 0,
                "timed_out": False,
                "private_log_name": log.name,
                "private_log_sha256": hashlib.sha256(log.read_bytes()).hexdigest(),
            }
        )
    metadata = {
        "checkout": str(checkout),
        "head": "a" * 40,
        "source_head": "b" * 40,
        "files": {},
        "install_results": rows,
        "install_directory": str(private),
    }
    (private / "installed-stage.json").write_text(json.dumps(metadata))
    monkeypatch.setattr(verify_m2, "ROOT", checkout)
    monkeypatch.setattr("scripts.verify_m2.sys.prefix", str(checkout / ".venv"))
    monkeypatch.setattr(verify_m2, "committed_head", lambda _: "a" * 40)
    monkeypatch.setattr(verify_m2, "source_inventory", lambda _: {})
    monkeypatch.setattr(verify_m2, "pinned_environment", lambda _: {})
    monkeypatch.setattr(
        verify_m2,
        "docker_resource_inventory",
        lambda: {"containers": {}, "volumes": {}, "networks": {}},
    )
    events = []

    class Stack:
        directory = private
        project = "gridcrew-m2-verify-abcdef123456"

        def __init__(self) -> None:
            self.results: list[dict[str, Any]] = []

        def run(self, label: str, *args: Any, **kwargs: Any) -> None:
            events.append(label)
            self.results.append({"label": label, "exit_code": 0, "seconds": 0.01})

    monkeypatch.setattr(verify_m2, "SourceStack", Stack)
    monkeypatch.setattr(verify_m2, "pytest_result", lambda *_: {"passed": 1})

    def source(*_: Any) -> dict[str, Any]:
        events.append("source")
        return {
            name: {"passed": 1}
            for name in ("platform", "execution", "execution_browser", "platform_browser")
        }

    def platform(*_: Any) -> dict[str, Any]:
        events.append("platform_restore")
        if failure == "platform_restore":
            raise RuntimeError("actual stage fixture failed")
        return {"pytest": {"passed": 1}, "browser": {"passed": 1}}

    def execution(_: Any, kind: str, __: Any) -> dict[str, Any]:
        events.append(kind)
        if failure == kind:
            raise RuntimeError("actual stage fixture failed")
        return {"pytest": {"passed": 1}, "browser": {"passed": 1}}

    monkeypatch.setattr(verify_m2, "source_core", source)
    monkeypatch.setattr(verify_m2, "platform_restore", platform)
    monkeypatch.setattr(verify_m2, "execution_restore", execution)
    monkeypatch.setattr(
        verify_m2, "verify_preexisting_resources", lambda _: events.append("resources")
    )
    if failure is None:
        result = verify_m2.installed_gate(private)
        assert events == [
            "temporal-test-server-prerequisite",
            "quality",
            "source",
            "platform_restore",
            "persistence",
            "business",
            "resources",
        ]
        assert result["s7_implementation_gate_passed"] is True
        assert set(result["gates"]) == verify_m2.GATES
        assert result["candidate_commit"] is None
        assert (private / "implementation-report.md").is_file()
    else:
        with pytest.raises(RuntimeError, match="stage fixture failed"):
            verify_m2.installed_gate(private)
        assert "resources" not in events
        assert not (private / "implementation-results.json").exists()
        failed = json.loads((private / "failed-stage.json").read_text())
        assert failed["s7_implementation_gate_passed"] is False
        assert failed["resources_retained"] is True
