"""Create a portable GridCrew M-1C baseline ZIP without modifying source files."""

from __future__ import annotations

import argparse
import hashlib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "artifacts" / "GridCrew_M-1C-baseline.zip"
EXCLUDED_PARTS = {
    ".git",
    ".tools",
    "artifacts",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "build",
    "coverage",
    "logs",
    "docker-data",
    ".docker-data",
}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".log", ".tmp", ".pem", ".key", ".p12", ".pfx"}


def include(path: Path) -> bool:
    relative = path.relative_to(ROOT)
    if any(part in EXCLUDED_PARTS for part in relative.parts):
        return False
    if path.name in {
        ".env",
        ".DS_Store",
        "PORTABLE_ARCHIVE_VERIFICATION_V3.1.md",
    } or path.name.startswith("~$"):
        return False
    if path.suffix.lower() in EXCLUDED_SUFFIXES:
        return False
    return "secret" not in path.name.lower() and "token" not in path.name.lower()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists() and not args.force:
        parser.error(f"archive already exists: {output}; use --force to overwrite")
    output.parent.mkdir(parents=True, exist_ok=True)
    files = [path for path in ROOT.rglob("*") if path.is_file() and include(path)]
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            archive.write(path, path.relative_to(ROOT).as_posix())
    print(f"ZIP: {output}")
    print(f"SHA-256: {sha256(output)}")
    print(f"Files: {len(files)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
