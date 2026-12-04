"""Fail when committed OpenAPI or TypeScript contracts have drifted."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRACKED_OPENAPI = ROOT / "packages/ts/contracts/openapi.json"
TRACKED_TYPES = ROOT / "packages/ts/contracts/src/generated.ts"


def run(command: list[str]) -> None:
    completed = subprocess.run(command, cwd=ROOT, check=False)
    if completed.returncode:
        raise SystemExit(completed.returncode)


def assert_identical(expected: Path, generated: Path) -> None:
    if not expected.is_file() or expected.read_bytes() != generated.read_bytes():
        raise SystemExit(
            f"Generated contract drift detected: {expected.relative_to(ROOT)}. "
            "Run `pnpm contracts:generate` and commit the result."
        )


def main() -> int:
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        raise SystemExit("pnpm is required to check generated contracts")

    with tempfile.TemporaryDirectory(prefix="gridcrew-contracts-") as temp_dir:
        temp = Path(temp_dir)
        generated_openapi = temp / "openapi.json"
        generated_types = temp / "generated.ts"
        run(
            [
                sys.executable,
                str(ROOT / "scripts/generate_openapi.py"),
                "--output",
                str(generated_openapi),
            ]
        )
        run(
            [
                pnpm,
                "exec",
                "openapi-typescript",
                str(generated_openapi),
                "--output",
                str(generated_types),
            ]
        )
        run(
            [
                pnpm,
                "exec",
                "prettier",
                "--config",
                str(ROOT / ".prettierrc.json"),
                "--write",
                str(generated_types),
            ]
        )
        assert_identical(TRACKED_OPENAPI, generated_openapi)
        assert_identical(TRACKED_TYPES, generated_types)

    print("OpenAPI and TypeScript contracts are reproducible and current")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
