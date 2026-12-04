"""Scan tracked and candidate source files for common committed secret formats."""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_FILE_BYTES = 2_000_000

TOKEN_PATTERNS = {
    "private key": re.compile(
        (r"-----BEGIN " + r"(?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----").encode()
    ),
    "AWS access key": re.compile(rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "GitHub token": re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{30,255}\b"),
    "GitLab token": re.compile(rb"\bglpat-[A-Za-z0-9_-]{20,255}\b"),
    "Slack token": re.compile(rb"\bxox[baprs]-[A-Za-z0-9-]{20,255}\b"),
    "Stripe live key": re.compile(rb"\bsk_live_[A-Za-z0-9]{20,255}\b"),
}
SENSITIVE_ASSIGNMENT = re.compile(
    rb"(?i)\b(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)\b"
    rb"\s*[:=]\s*[\"']?([^\"'\s,;}{]+)"
)
PLACEHOLDER_MARKERS = (
    b"change-me",
    b"example",
    b"dummy",
    b"placeholder",
    b"openapi",
    b"test-secret",
)


def candidate_files() -> list[Path]:
    command = [
        "git",
        "ls-files",
        "--cached",
        "--others",
        "--exclude-standard",
        "-z",
    ]
    completed = subprocess.run(command, cwd=ROOT, check=True, capture_output=True)
    return [ROOT / item.decode() for item in completed.stdout.split(b"\0") if item]


def assignment_is_placeholder(value: bytes) -> bool:
    lowered = value.lower()
    if not value or len(value) < 12:
        return True
    if any(marker in lowered for marker in PLACEHOLDER_MARKERS):
        return True
    if lowered.startswith((b"secret://", b"//")):
        return True
    if re.fullmatch(rb"[a-z][a-z0-9_]*_(?:password|secret|token|key)", lowered):
        return True
    if any(character in value for character in (b"$", b"{", b"}", b"(")):
        return True
    return False


def scan_file(path: Path) -> list[str]:
    try:
        data = path.read_bytes()
    except OSError as error:
        return [f"{path}: cannot read file: {error}"]
    if len(data) > MAX_FILE_BYTES or b"\0" in data:
        return []

    references: list[tuple[int, int]] = []
    if path.suffix == ".py":
        try:
            tree = ast.parse(data)
            lines = data.splitlines(keepends=True)
            offsets = [0]
            for source_line in lines:
                offsets.append(offsets[-1] + len(source_line))
            for node in ast.walk(tree):
                if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
                    assert node.end_lineno is not None and node.end_col_offset is not None
                    references.append(
                        (
                            offsets[node.lineno - 1] + node.col_offset,
                            offsets[node.end_lineno - 1] + node.end_col_offset,
                        )
                    )
        except (SyntaxError, ValueError):
            # Invalid Python never acquires an expression exemption.
            references = []

    findings: list[str] = []
    for label, pattern in TOKEN_PATTERNS.items():
        for match in pattern.finditer(data):
            line = data.count(b"\n", 0, match.start()) + 1
            findings.append(f"{path}:{line}: possible {label}")
    for match in SENSITIVE_ASSIGNMENT.finditer(data):
        value = match.group(1)
        if any(
            start == match.start(1)
            and end <= match.end(1)
            and not data[end : match.end(1)].strip(b")]")
            for start, end in references
        ):
            continue
        if assignment_is_placeholder(value):
            continue
        line = data.count(b"\n", 0, match.start()) + 1
        findings.append(f"{path}:{line}: possible hard-coded secret assignment")
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_args()

    paths = [path.resolve() for path in args.paths] if args.paths else candidate_files()
    findings = [finding for path in paths for finding in scan_file(path)]
    if findings:
        print("Secret scan failed:")
        for finding in findings:
            print(f"- {finding}")
        return 1
    print(f"Secret scan passed for {len(paths)} source files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
