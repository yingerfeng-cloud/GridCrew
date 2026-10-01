"""Continuation does not reuse business facts or reset the resource baseline."""

import hashlib
import json
from pathlib import Path
from typing import Any, cast

import pytest

from scripts import m2_verification_resume as resume
from scripts.m2_verification_restore import write_private_json
from scripts.m2_verification_runner import SourceStack


def attempt(tmp_path: Path) -> tuple[Path, Path, dict[str, Any]]:
    root = tmp_path / "checkout"
    for name in (
        "uv.lock",
        "pnpm-lock.yaml",
        "infra/compose/compose.yaml",
        "infra/compose/disaster-recovery-test.yaml",
        "migrations/versions/test.py",
    ):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("software fixture\n")
    source = tmp_path / "gridcrew-m2-verify-fixture"
    source.mkdir(mode=0o700)
    (source / "quality.log").write_bytes(b"software fixture\n")
    private = tmp_path / "gridcrew-m2-acceptance-fixture"
    private.mkdir(mode=0o700)
    owned = {"project": "gridcrew-m2-verify-abcdef123456", "private_directory": str(source)}
    failed = {
        "s7_implementation_gate_passed": False,
        "candidate_commit": None,
        "completed_gates": ["quality"],
        "error_type": "TimeoutExpired",
        "resources_retained": True,
        "owned_source": owned["project"],
        "private_source_directory": str(source),
        "commands": [
            {
                "label": "quality",
                "exit_code": 0,
                "private_log_name": "quality.log",
                "private_log_sha256": hashlib.sha256(b"software fixture\n").hexdigest(),
            },
            *[
                {"label": "compose", "arguments": arguments, "exit_code": code}
                for arguments, code in (
                    (
                        [
                            "up",
                            "-d",
                            "--wait",
                            "--wait-timeout",
                            "240",
                            "postgres",
                            "seaweedfs",
                            "keycloak",
                            "temporal",
                        ],
                        0,
                    ),
                    (["up", "-d", "--no-deps", "keycloak-init", "temporal-namespace"], 0),
                    (["run", "--rm", "migrate"], 0),
                    (["up", "-d", "--build", "--wait", "--wait-timeout", "240"], 1),
                )
            ],
        ],
    }
    for name, value in (
        ("owned-source.json", owned),
        ("failed-stage.json", failed),
        ("installed-stage.json", {"files": inventory(root)}),
        (
            "resources-before.json",
            {k: {"existing": {"id": "preserved"}} for k in ("containers", "volumes", "networks")},
        ),
    ):
        write_private_json(private / name, value)
    return private, root, failed


def inventory(root: Path) -> dict[str, Any]:
    return {
        str(path.relative_to(root)): {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "executable": False,
        }
        for path in root.rglob("*")
        if path.is_file()
    }


def test_original_failure_keeps_original_before_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private, root, _ = attempt(tmp_path)
    monkeypatch.setattr(resume, "source_inventory", inventory)
    owned, before = resume.original_attempt(private, root)
    assert owned["project"] == "gridcrew-m2-verify-abcdef123456"
    assert before == {
        k: {"existing": {"id": "preserved"}} for k in ("containers", "volumes", "networks")
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("completed_gates", ["quality", "source"]),
        ("candidate_commit", "a" * 40),
        ("error_type", "unrelated failure"),
        ("resources_retained", False),
        ("owned_source", "gridcrew-m1-round3a"),
    ],
)
def test_business_started_or_foreign_attempt_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, value: Any
) -> None:
    private, root, failed = attempt(tmp_path)
    failed[field] = value
    (private / "failed-stage.json").write_text(json.dumps(failed))
    monkeypatch.setattr(resume, "source_inventory", inventory)
    with pytest.raises(RuntimeError, match="pre-business build failure"):
        resume.original_attempt(private, root)


@pytest.mark.parametrize("change", ["schema", "lock", "log", "permissions", "symlink"])
def test_changed_prerequisites_or_untrusted_media_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    private, root, _ = attempt(tmp_path)
    if change == "schema":
        (root / "migrations/versions/new.py").write_text("new migration")
    elif change == "lock":
        (root / "uv.lock").write_text("changed lock")
    elif change == "log":
        (tmp_path / "gridcrew-m2-verify-fixture/quality.log").write_text("changed log")
    elif change == "permissions":
        (private / "failed-stage.json").chmod(0o644)
    else:
        alias = tmp_path / "gridcrew-m2-acceptance-symlink"
        alias.symlink_to(private, target_is_directory=True)
        private = alias
    monkeypatch.setattr(resume, "source_inventory", inventory)
    with pytest.raises(RuntimeError):
        resume.original_attempt(private, root)


@pytest.mark.parametrize("change", [None, "leaked", "recreated", "foreign-volume"])
def test_resources_must_be_exact_original_plus_own_prerequisites(
    monkeypatch: pytest.MonkeyPatch, change: str | None
) -> None:
    project = "gridcrew-m2-verify-abcdef123456"
    fake = type("Stack", (), {"project": project})()
    before = {k: {"existing": {"id": "preserved"}} for k in ("containers", "volumes", "networks")}
    after = {k: dict(v) for k, v in before.items()}
    after["containers"].update({f"c{i}": {"id": f"c{i}"} for i in range(7)})
    after["volumes"].update(
        {
            f"{project}_gridcrew-{suffix}": {"project": project}
            for suffix in ("postgres", "seaweedfs")
        }
    )
    after["networks"]["own-net"] = {"project": project, "name": f"{project}-net"}
    if change == "leaked":
        after["containers"]["unrelated-new"] = {"id": "unrelated-new"}
    elif change == "recreated":
        after["containers"]["existing"] = {"id": "different"}
    elif change == "foreign-volume":
        after["volumes"][f"{project}_gridcrew-postgres"] = {"project": "foreign"}
    monkeypatch.setattr(resume, "docker_resource_inventory", lambda: after)
    monkeypatch.setattr(resume, "owned_service_ids", lambda _: {f"s{i}": f"c{i}" for i in range(7)})
    if change is None:
        assert resume.prerequisite_resources(before, cast(SourceStack, fake)) == {
            "containers": 8,
            "volumes": 3,
            "networks": 2,
        }
    else:
        with pytest.raises(RuntimeError):
            resume.prerequisite_resources(before, cast(SourceStack, fake))
