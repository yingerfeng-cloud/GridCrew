"""Cross-platform command runner for the GridCrew workspace."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = ROOT / "infra/compose/compose.yaml"


def run(command: Sequence[str], *, env: dict[str, str] | None = None) -> None:
    print(f"+ {' '.join(command)}", flush=True)
    completed = subprocess.run(command, cwd=ROOT, env=env, check=False)
    if completed.returncode:
        raise SystemExit(completed.returncode)


def executable(name: str) -> str | None:
    return shutil.which(name)


def compose(*arguments: str) -> None:
    if not COMPOSE_FILE.is_file():
        raise SystemExit(f"Compose file is not available yet: {COMPOSE_FILE}")
    env_file = Path(os.environ.get("GRIDCREW_ENV_FILE", ROOT / ".env"))
    if not env_file.is_file():
        raise SystemExit(
            f"Local environment file is missing: {env_file}. Copy .env.example to .env first."
        )
    run(["docker", "compose", "--env-file", str(env_file), "-f", str(COMPOSE_FILE), *arguments])


def doctor(_: argparse.Namespace) -> None:
    expected = {
        "git": "Git 2.x",
        "docker": "Docker Desktop with Compose v2",
        "node": "Node.js 24.18.0",
        "pnpm": "pnpm 11.17.0",
        "python": "Python 3.13.14",
        "uv": "uv 0.12.16",
    }
    missing = []
    for name, description in expected.items():
        path = executable(name)
        if path:
            print(f"OK   {name:<8} {path}")
        else:
            print(f"MISS {name:<8} expected {description}")
            missing.append(name)
    if executable("docker"):
        run(["docker", "compose", "version"])
    if missing:
        raise SystemExit("Missing required tools: " + ", ".join(missing))


def bootstrap(_: argparse.Namespace) -> None:
    run(["pnpm", "install", "--frozen-lockfile"])
    run(["uv", "sync", "--frozen"])


def up(_: argparse.Namespace) -> None:
    compose(
        "--profile",
        "core",
        "--profile",
        "observability",
        "--profile",
        "web",
        "up",
        "-d",
        "--build",
        "--wait",
        "--wait-timeout",
        "240",
    )


def down(_: argparse.Namespace) -> None:
    compose("--profile", "core", "--profile", "observability", "--profile", "web", "down")


def status(_: argparse.Namespace) -> None:
    compose("--profile", "core", "--profile", "observability", "--profile", "web", "ps")


def migrate(_: argparse.Namespace) -> None:
    compose("run", "--rm", "migrate")


def smoke(_: argparse.Namespace) -> None:
    run(["uv", "run", "python", "scripts/run_smoke.py"])


def test(_: argparse.Namespace) -> None:
    run(["pnpm", "-r", "test"])
    run(["uv", "run", "python", "-m", "pytest", "-m", "not integration and not e2e"])


def security(_: argparse.Namespace) -> None:
    run(["uv", "run", "python", "scripts/security_scan.py"])
    run(["uv", "run", "python", "scripts/license_gate.py"])


def check(_: argparse.Namespace) -> None:
    run(["pnpm", "check"])
    run(["uv", "run", "ruff", "format", "--check", "."])
    run(["uv", "run", "ruff", "check", "."])
    run(["uv", "run", "mypy", "."])
    run(["uv", "run", "python", "-m", "pytest", "-m", "not integration and not e2e"])
    run(["uv", "run", "python", "scripts/security_scan.py"])
    run(["uv", "run", "python", "scripts/license_gate.py"])
    run(
        [
            sys.executable,
            "scripts/verify_project_baseline.py",
            "--strict",
            "--check-git",
            "--check-docx",
            "--check-prototype",
            "--check-archive",
        ]
    )


def verify_m1(_: argparse.Namespace) -> None:
    run([sys.executable, "scripts/verify_m1.py"])


def verify_m2(args: argparse.Namespace) -> None:
    command = [sys.executable, "scripts/verify_m2.py"]
    if getattr(args, "resume_owned_attempt", None):
        command.extend(["--resume-owned-attempt", str(args.resume_owned_attempt)])
    run(command)


COMMANDS = {
    "doctor": doctor,
    "bootstrap": bootstrap,
    "up": up,
    "down": down,
    "status": status,
    "migrate": migrate,
    "smoke": smoke,
    "test": test,
    "check": check,
    "security": security,
    "verify-m1": verify_m1,
    "verify-m2": verify_m2,
}


def main() -> int:
    os.chdir(ROOT)
    parser = argparse.ArgumentParser(description="GridCrew workspace command runner")
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--resume-owned-attempt", type=Path)
    args = parser.parse_args()
    if args.resume_owned_attempt and args.command != "verify-m2":
        parser.error("--resume-owned-attempt is only available for verify-m2")
    COMMANDS[args.command](args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
