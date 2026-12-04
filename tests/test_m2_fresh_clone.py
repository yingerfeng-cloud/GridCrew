"""Fresh S7 verification must never silently test the developer checkout."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import m2_fresh_clone


def source_repository(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q")
    (source / "tracked.txt").write_text("before\n")
    (source / "deleted.txt").write_text("delete in snapshot\n")
    (source / ".gitignore").write_text(".env\n")
    git(source, "add", ".")
    git(
        source,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@gridcrew.invalid",
        "commit",
        "-q",
        "-m",
        "initial",
    )
    return source


def test_private_working_snapshot_preserves_primary_head_index_and_ignored_files(
    tmp_path: Path,
) -> None:
    source = source_repository(tmp_path)
    (source / "tracked.txt").write_text("working change\n")
    (source / "deleted.txt").unlink()
    (source / "new.txt").write_text("new implementation\n")
    (source / ".env").write_text("ignored local configuration\n")
    head = git(source, "rev-parse", "HEAD")
    index = (source / ".git/index").read_bytes()
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    snapshot = m2_fresh_clone.working_snapshot(source, private, dict(os.environ))
    repository = Path(snapshot["repository"])
    assert git(source, "rev-parse", "HEAD") == head == snapshot["source_head"]
    assert (source / ".git/index").read_bytes() == index
    assert snapshot["candidate_commit"] is None
    assert snapshot["primary_repository_modified"] is False
    assert snapshot["verification_commit"] != head
    assert (repository / "tracked.txt").read_text() == "working change\n"
    assert (repository / "new.txt").read_text() == "new implementation\n"
    assert not (repository / "deleted.txt").exists()
    assert not (repository / ".env").exists()
    assert m2_fresh_clone.committed_head(repository) == snapshot["verification_commit"]
    assert m2_fresh_clone.source_inventory(repository) == m2_fresh_clone.source_inventory(source)


@pytest.mark.parametrize("unsafe", ["symlink", "credential", "nonempty", "public"])
def test_working_snapshot_rejects_unsafe_sources_and_destinations(
    tmp_path: Path, unsafe: str
) -> None:
    source = source_repository(tmp_path)
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    if unsafe == "symlink":
        (source / "link.txt").symlink_to(source / "tracked.txt")
    elif unsafe == "credential":
        (source / "local.key").write_text("not a real credential\n")
    elif unsafe == "nonempty":
        (private / "other.txt").write_text("existing\n")
    else:
        private.chmod(0o755)
    with pytest.raises(RuntimeError):
        m2_fresh_clone.working_snapshot(source, private, dict(os.environ))
    assert not (private / "repository").exists()


def git(repository: Path, *arguments: str) -> str:
    executable = shutil.which("git")
    assert executable is not None
    return (
        subprocess.check_output(  # noqa: S603 - fixed executable and owned test repository
            [executable, *arguments], cwd=repository, timeout=15
        )
        .decode()
        .strip()
    )


def test_clone_uses_exact_commit_and_refuses_dirty_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q")
    tracked = source / "tracked.txt"
    tracked.write_text("committed source\n")
    git(source, "add", "tracked.txt")
    git(
        source,
        "-c",
        "user.name=GridCrew Test",
        "-c",
        "user.email=gridcrew-test@invalid.example",
        "commit",
        "-q",
        "-m",
        "test source",
    )
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setattr("scripts.m2_fresh_clone.tempfile.mkdtemp", lambda **_: str(private))
    clone = m2_fresh_clone.FreshClone(source)
    head = clone.clone_checkout(dict(os.environ))
    assert head == git(source, "rev-parse", "HEAD") == git(clone.checkout, "rev-parse", "HEAD")
    assert (clone.checkout / "tracked.txt").read_text() == "committed source\n"
    assert (clone.checkout / ".git").resolve() != (source / ".git").resolve()
    assert clone.results[0]["exit_code"] == 0
    assert (private / "fresh-git-clone.log").stat().st_mode & 0o777 == 0o600
    tracked.write_text("uncommitted source\n")
    with pytest.raises(RuntimeError, match="uncommitted"):
        m2_fresh_clone.committed_head(source)


@pytest.mark.parametrize(
    "uv_version",
    ["uv 0.12.16", "uv 0.12.16 (761ff1379 2026-09-17 aarch64-apple-darwin)"],
)
def test_pinned_environment_does_not_inherit_user_gridcrew_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, uv_version: str
) -> None:
    monkeypatch.setenv("GRIDCREW_ENV_FILE", "/user/environment")
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", "/user/borrowed-venv")
    monkeypatch.setenv("PYTHONPATH", "/user/borrowed-code")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k hidden_subset")
    checked: list[tuple[str, ...]] = []

    def version(command: tuple[str, ...], **_: object) -> bytes:
        checked.append(command)
        return {
            ("node", "--version"): b"v24.18.0\n",
            ("pnpm", "--version"): b"11.17.0\n",
            ("uv", "--version"): uv_version.encode(),
            ("git", "--version"): b"git version 2.50\n",
            ("docker", "compose", "version"): b"Docker Compose version v5\n",
        }[command]

    monkeypatch.setattr("scripts.m2_fresh_clone.subprocess.check_output", version)
    monkeypatch.setattr("scripts.m2_fresh_clone.platform.python_version", lambda: "3.13.14")
    environment = m2_fresh_clone.pinned_environment(tmp_path)
    assert "GRIDCREW_ENV_FILE" not in environment
    assert "UV_PROJECT_ENVIRONMENT" not in environment
    assert "PYTHONPATH" not in environment
    assert "PYTEST_ADDOPTS" not in environment
    assert environment["CI"] == "1"
    assert environment["pnpm_config_verify_deps_before_run"] == "error"
    assert len(checked) == 5
    with pytest.raises(RuntimeError, match="tool version differs: uv"):
        uv_version = "uv 0.12.17 (new-build)"
        m2_fresh_clone.pinned_environment(tmp_path)
    with pytest.raises(RuntimeError, match="locked Python"):
        monkeypatch.setattr("scripts.m2_fresh_clone.platform.python_version", lambda: "3.13.15")
        m2_fresh_clone.pinned_environment(tmp_path)
