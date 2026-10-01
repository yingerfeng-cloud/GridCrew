"""Restore orchestration safeguards; not substitutes for real restore evidence."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import m2_verification_restore as restore
from scripts.verify_m2_persistence_restore import empty_owned_workspace


@pytest.mark.parametrize("invalid", ["name", "public", "nonempty", "symlink"])
def test_new_restore_workspace_refuses_unowned_media(tmp_path: Path, invalid: str) -> None:
    directory = tmp_path / "gridcrew-m2-s6-dr-owned"
    directory.mkdir(mode=0o700)
    if invalid == "name":
        directory = tmp_path
    elif invalid == "public":
        directory.chmod(0o755)
    elif invalid == "nonempty":
        (directory / "source.env").write_text("prior attempt\n")
    else:
        link = tmp_path / "gridcrew-m2-s6-dr-link"
        link.symlink_to(directory, target_is_directory=True)
        directory = link
    with pytest.raises(RuntimeError, match="empty owned private"):
        empty_owned_workspace(directory, "gridcrew-m2-s6-dr-")


def test_new_restore_workspace_accepts_only_empty_private_media(tmp_path: Path) -> None:
    directory = tmp_path / "gridcrew-m2-s6-dr-owned"
    directory.mkdir(mode=0o700)
    assert empty_owned_workspace(directory, "gridcrew-m2-s6-dr-") == directory.resolve()


def original_tasks(tmp_path: Path) -> None:
    tasks = {}
    recovered = {}
    for name in restore.RESTORED_TASK_NAMES:
        tasks[name] = {
            "id": name,
            "business_key": f"owned-{name}",
            "execution": {"run_id": f"original-run-{name}", "workflow_id": name},
        }
        recovered[name] = {
            "task_id": name,
            "run_id": f"original-run-{name}",
            "workflow_id": name,
            "final_state": "cancelled" if name == "compensation_pending" else "completed",
            "checksum": "a" * 64,
        }
    (tmp_path / "original-business-references.json").write_text(json.dumps({"tasks": tasks}))
    (tmp_path / "business-restore-reference.json").write_text(json.dumps({"tasks": recovered}))


def test_restored_browser_uses_all_original_tasks_and_runs(tmp_path: Path) -> None:
    original_tasks(tmp_path)
    references = restore.restored_task_expectations(tmp_path)
    assert len(references["tasks"]) == 5
    assert references["tasks"][3]["final_state"] == "cancelled"
    assert "not browser-driven recovery" in references["browser_scope"]


@pytest.mark.parametrize("field", ["task_id", "workflow_id", "run_id", "final_state"])
def test_restored_browser_rejects_replacement_tasks_or_runs(tmp_path: Path, field: str) -> None:
    original_tasks(tmp_path)
    path = tmp_path / "business-restore-reference.json"
    document = json.loads(path.read_text())
    document["tasks"]["waiting_input"][field] = "replacement"
    path.write_text(json.dumps(document))
    with pytest.raises(RuntimeError, match="unchanged original task and Run"):
        restore.restored_task_expectations(tmp_path)


def test_browser_port_overlay_preserves_original_identity_and_configuration() -> None:
    configured = {"GRIDCREW_M2_DR_API_PORT": "12345", "GRIDCREW_OIDC_ISSUER": "original"}
    projected = restore.browser_values(configured)
    assert configured["GRIDCREW_M2_DR_API_PORT"] == "12345"
    assert projected["GRIDCREW_M2_DR_API_PORT"] == "8000"
    assert projected["GRIDCREW_OIDC_ISSUER"] == "original"


def test_owned_cleanup_refuses_foreign_project_before_docker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "target.env"
    path.write_text("GRIDCREW_COMPOSE_PROJECT_NAME=round3a\nGRIDCREW_ENV=test\n")
    path.chmod(0o600)
    monkeypatch.setattr(
        restore, "owned_service_ids", lambda _: pytest.fail("must not inspect foreign project")
    )
    with pytest.raises(RuntimeError, match="outside verification scope"):
        restore.owned_cleanup(path)


@pytest.mark.parametrize("invalid", ["project", "name", "id", "duplicate"])
def test_service_adapter_refuses_wrong_labels_or_identity(
    monkeypatch: pytest.MonkeyPatch, invalid: str
) -> None:
    project = "gridcrew-m2-platform-restore-abcdef123456"
    row = {
        "id": "a" * 64,
        "name": f"/{project}-postgres-1",
        "project": project,
        "service": "postgres",
    }
    if invalid == "project":
        row["project"] = "round3a"
    elif invalid == "name":
        row["name"] = "/round3a-postgres-1"
    elif invalid == "id":
        row["id"] = "not-a-docker-id"
    raw = json.dumps(row)
    monkeypatch.setattr(
        restore,
        "_docker",
        lambda command: (
            "a " + "b"
            if command[0] == "ps" and invalid == "duplicate"
            else "a"
            if command[0] == "ps"
            else raw + "\n" + raw
            if invalid == "duplicate"
            else raw
        ),
    )
    with pytest.raises(RuntimeError, match="identity or labels"):
        restore.owned_service_ids(project)
