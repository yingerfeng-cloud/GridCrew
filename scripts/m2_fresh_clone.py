"""Fail-closed, independently installed checkout for the S7 implementation gate."""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from scripts.verify_m2_persistence_restore import ROOT

SHA = re.compile(r"[0-9a-f]{40}")
VERSIONS = {
    ("node", "--version"): "v24.18.0",
    ("pnpm", "--version"): "11.17.0",
    ("uv", "--version"): "uv 0.12.16",
}


def source_inventory(source: Path) -> dict[str, dict[str, Any]]:
    """Hash only versioned/nonignored regular files, never a borrowed runtime."""
    names = (
        subprocess.check_output(
            [
                "git",
                "--no-optional-locks",
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            cwd=source,
            timeout=30,
        )
        .decode()
        .split("\0")
    )
    result: dict[str, dict[str, Any]] = {}
    for name in sorted(set(names) - {""}):
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or ".git" in relative.parts:
            raise RuntimeError("verification snapshot refuses unsafe Git paths")
        path = source / relative
        if any(
            (source / Path(*relative.parts[:index])).is_symlink()
            for index in range(1, len(relative.parts) + 1)
        ):
            raise RuntimeError("verification snapshot refuses symlinks")
        if not path.exists():
            continue  # A tracked deletion must also be present in the private snapshot.
        if not path.is_file():
            raise RuntimeError("verification snapshot refuses submodules/nonregular files")
        if relative.name == ".env" or relative.suffix in {".pem", ".key"}:
            raise RuntimeError("verification snapshot refuses credential files")
        result[name] = {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "executable": bool(path.stat().st_mode & 0o111),
        }
    return result


def working_snapshot(source: Path, directory: Path, environment: dict[str, str]) -> dict[str, Any]:
    """Commit only in a private repository; primary HEAD/index are untouched.

    This is a pre-gate verification artifact, not the S7 stage commit or frozen
    candidate. The same bytes must subsequently be checked against that commit.
    """
    if directory.is_symlink() or not directory.is_dir() or directory.stat().st_mode & 0o077:
        raise RuntimeError("verification snapshot requires an empty private directory")
    if any(directory.iterdir()):
        raise RuntimeError("verification snapshot destination is not empty")
    source = source.resolve()
    before = source_inventory(source)
    head = (
        subprocess.check_output(
            ["git", "--no-optional-locks", "rev-parse", "HEAD"], cwd=source, timeout=15
        )
        .decode()
        .strip()
    )
    if not SHA.fullmatch(head):
        raise RuntimeError("verification snapshot cannot resolve source HEAD")
    repository = directory / "repository"
    subprocess.run(
        ["git", "clone", "--no-hardlinks", "--quiet", str(source), str(repository)],
        env=environment,
        check=True,
        timeout=120,
    )
    tracked = (
        subprocess.check_output(["git", "ls-files", "-z"], cwd=repository, timeout=30)
        .decode()
        .split("\0")
    )
    for name in set(tracked) - {""} - set(before):
        path = repository / name
        if not path.is_file() or path.is_symlink():
            raise RuntimeError("verification snapshot cannot safely copy a deletion")
        path.unlink()
    for name in before:
        destination = repository / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, destination)
    after_head = (
        subprocess.check_output(
            ["git", "--no-optional-locks", "rev-parse", "HEAD"], cwd=source, timeout=15
        )
        .decode()
        .strip()
    )
    if source_inventory(source) != before or after_head != head:
        raise RuntimeError("source changed during verification snapshot; do not run this snapshot")
    git = [
        "git",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "user.name=GridCrew Verification",
        "-c",
        "user.email=verification@gridcrew.invalid",
    ]
    subprocess.run([*git, "add", "--all"], cwd=repository, env=environment, check=True, timeout=30)
    subprocess.run(
        [*git, "commit", "--allow-empty", "--quiet", "-m", "Private S7 verification snapshot"],
        cwd=repository,
        env=environment,
        check=True,
        timeout=30,
    )
    if source_inventory(repository) != before:
        raise RuntimeError("private verification snapshot differs from source bytes")
    return {
        "source_head": head,
        "verification_commit": committed_head(repository),
        "repository": str(repository),
        "files": before,
        "candidate_commit": None,
        "primary_repository_modified": False,
    }


def pinned_environment(source: Path) -> dict[str, str]:
    """Prefer the local distribution, then enforce exact runtime versions."""
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("GRIDCREW_")
        and name
        not in {
            "VIRTUAL_ENV",
            "UV_PROJECT",
            "UV_PROJECT_ENVIRONMENT",
            "PYTHONPATH",
            "PYTHONHOME",
            "PYTEST_ADDOPTS",
        }
    }
    # Verification is noninteractive. Scripts must reject stale dependencies,
    # never silently reinstall them; explicit locked installs remain mandatory.
    environment.update({"CI": "1", "pnpm_config_verify_deps_before_run": "error"})
    node = source / ".tools/node/node-v24.18.0-darwin-arm64/bin"
    uv = source / ".tools/bin"
    corepack = source / ".tools/corepack"
    prefixes = [str(path) for path in (node, uv) if path.is_dir()]
    environment["PATH"] = os.pathsep.join((*prefixes, environment.get("PATH", "")))
    if corepack.is_dir():
        environment["COREPACK_HOME"] = str(corepack)
    if platform.python_version() != "3.13.14":
        raise RuntimeError("M2 verification requires locked Python 3.13.14")
    for command, expected in VERSIONS.items():
        actual = subprocess.check_output(command, env=environment, timeout=15).decode().strip()
        # uv appends its official build identity to --version. The exact
        # semantic version remains mandatory; build metadata is not a mismatch.
        matches = actual == expected or (
            command[0] == "uv"
            and re.fullmatch(re.escape(expected) + r" \([^()\r\n]+\)", actual) is not None
        )
        if not matches:
            raise RuntimeError(f"M2 verification tool version differs: {command[0]}")
    availability: tuple[tuple[str, ...], ...] = (
        ("git", "--version"),
        ("docker", "compose", "version"),
    )
    for availability_command in availability:
        subprocess.check_output(availability_command, env=environment, timeout=15)
    return environment


def committed_head(source: Path) -> str:
    state = subprocess.check_output(
        ["git", "status", "--porcelain=v1", "--untracked-files=all"],
        cwd=source,
        timeout=15,
    )
    if state.strip():
        raise RuntimeError("M2 fresh-clone gate refuses uncommitted or untracked source changes")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, timeout=15)
    candidate = head.decode().strip()
    if not SHA.fullmatch(candidate):
        raise RuntimeError("M2 fresh-clone gate could not resolve an exact source commit")
    return candidate


class FreshClone:
    """Keep a private clone and install logs on any failure for forensic review."""

    def __init__(self, source: Path = ROOT) -> None:
        self.source = source.resolve()
        self.directory = Path(tempfile.mkdtemp(prefix="gridcrew-m2-fresh-"))
        self.directory.chmod(0o700)
        self.checkout = self.directory / "checkout"
        self.head: str | None = None
        self.results: list[dict[str, Any]] = []

    def run(
        self,
        label: str,
        command: list[str],
        *,
        cwd: Path,
        environment: dict[str, str],
        timeout_seconds: int = 1800,
    ) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", label):
            raise RuntimeError("invalid fresh-clone gate label")
        log = self.directory / f"{label}.log"
        descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        started = time.monotonic()
        timed_out = False
        with os.fdopen(descriptor, "wb") as output:
            try:
                completed = subprocess.run(
                    command,
                    cwd=cwd,
                    env=environment,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    check=False,
                    timeout=timeout_seconds,
                )
                exit_code: int | None = completed.returncode
            except subprocess.TimeoutExpired:
                timed_out = True
                exit_code = None
        self.results.append(
            {
                "label": label,
                "exit_code": exit_code,
                "timed_out": timed_out,
                "seconds": round(time.monotonic() - started, 3),
                "private_log_name": log.name,
                "private_log_sha256": hashlib.sha256(log.read_bytes()).hexdigest(),
            }
        )
        if timed_out or exit_code != 0:
            raise RuntimeError(f"M2 {label} failed or timed out; private clone retained")

    def clone_checkout(self, environment: dict[str, str]) -> str:
        self.head = committed_head(self.source)
        self.run(
            "fresh-git-clone",
            ["git", "clone", "--no-hardlinks", "--quiet", str(self.source), str(self.checkout)],
            cwd=self.directory,
            environment=environment,
        )
        cloned = committed_head(self.checkout)
        if cloned != self.head or self.checkout.samefile(self.source):
            raise RuntimeError("fresh clone is not the exact isolated source commit")
        return self.head

    def install(self, environment: dict[str, str]) -> None:
        if self.head is None or committed_head(self.checkout) != self.head:
            raise RuntimeError("M2 install requires the exact fresh source commit")
        self.run(
            "fresh-pnpm-install",
            ["pnpm", "install", "--frozen-lockfile"],
            cwd=self.checkout,
            environment=environment,
        )
        self.run(
            "fresh-uv-sync",
            ["uv", "sync", "--frozen"],
            cwd=self.checkout,
            environment=environment,
        )
        if committed_head(self.checkout) != self.head:
            raise RuntimeError("locked dependency installation changed the fresh checkout")

    def prepare(self, environment: dict[str, str]) -> str:
        self.clone_checkout(environment)
        self.install(environment)
        assert self.head is not None
        return self.head
