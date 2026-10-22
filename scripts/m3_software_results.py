"""Bounded M3 software report verification against an independent full collection."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any

MAX_REPORT_BYTES = 16 * 1024 * 1024
MAX_NODEID_BYTES = 2 * 1024 * 1024
MAX_CASES = 50_000
REPORT_FIELDS = frozenset(
    {
        "schema_version",
        "collected",
        "test_cases",
        "passed",
        "failed",
        "skipped",
        "unexpected",
        "exit_code",
    }
)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("M3 report contains duplicate JSON fields")
        result[key] = value
    return result


def _read_private_report(path: Path) -> bytes:
    if path.suffix != ".json":
        raise ValueError("M3 report requires an explicit JSON file")
    try:
        absolute = path.absolute()
        if any(parent.is_symlink() for parent in (absolute, *absolute.parents)):
            raise ValueError("M3 report requires regular private files")
        parent = absolute.parent.stat()
        if stat.S_IMODE(parent.st_mode) != 0o700 or parent.st_uid != os.getuid():
            raise ValueError("M3 report requires an owned private directory")
        descriptor = os.open(absolute, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(before.st_mode)
                or stat.S_IMODE(before.st_mode) != 0o600
                or before.st_uid != os.getuid()
                or before.st_nlink != 1
                or not 0 < before.st_size <= MAX_REPORT_BYTES
            ):
                raise ValueError("M3 report requires a bounded owned 0600 file")
            raw = stream.read(MAX_REPORT_BYTES + 1)
            after = os.fstat(stream.fileno())
            if (
                len(raw) != before.st_size
                or len(raw) > MAX_REPORT_BYTES
                or (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns)
            ):
                raise ValueError("M3 report changed while being read")
    except OSError as error:
        raise ValueError("M3 report is unavailable or unsafe") from error
    return raw


def _source_file(node: str) -> str:
    if not isinstance(node, str) or not node or len(node.encode()) > MAX_NODEID_BYTES:
        raise ValueError("M3 collection contains an invalid bounded case identity")
    file, separator, _ = node.partition("::")
    parsed = PurePosixPath(file)
    if (
        not separator
        or parsed.is_absolute()
        or ".." in parsed.parts
        or "\\" in file
        or not file.endswith(".py")
        or "\x00" in node
    ):
        raise ValueError("M3 collection requires repository-relative Python cases")
    return file


def verify_pytest_result(path: Path, expected_nodeids: Sequence[str]) -> dict[str, object]:
    """Every declared case must pass exactly once; no raw parameter data is returned.

    M3's actual report exceeds the legacy M2 5,000,000-byte reader limit because
    three parameter IDs contain large negative-test fixtures. This separate reader
    preserves M2's limit, bounds M3 at 16 MiB, and requires a complete independent
    collection instead of inferring scope from the report being verified.
    """
    if isinstance(expected_nodeids, (str, bytes)):
        raise ValueError("M3 requires an explicit independent case collection")
    expected = list(expected_nodeids)
    if not 0 < len(expected) <= MAX_CASES:
        raise ValueError("M3 requires a bounded nonempty independent case collection")
    files = sorted({_source_file(node) for node in expected})
    if len(set(expected)) != len(expected):
        raise ValueError("M3 independent collection contains duplicate cases")
    raw = _read_private_report(path)
    try:
        report = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise ValueError("M3 report contains invalid bounded JSON") from error
    if not isinstance(report, dict) or set(report) != REPORT_FIELDS:
        raise ValueError("M3 report has an unrecognized strict schema")
    for name in ("schema_version", "passed", "failed", "skipped", "unexpected", "exit_code"):
        if type(report[name]) is not int:
            raise ValueError("M3 report counters must be actual integers")
    if (
        report["schema_version"] != 1
        or report["collected"] != expected
        or report["passed"] != len(expected)
        or any(report[name] != 0 for name in ("failed", "skipped", "unexpected", "exit_code"))
    ):
        raise ValueError("M3 requires the complete declared collection with zero exceptions")
    cases = report["test_cases"]
    if not isinstance(cases, list) or len(cases) != len(expected):
        raise ValueError("M3 requires a complete single outcome for every declared case")
    for node, case in zip(expected, cases, strict=True):
        if (
            not isinstance(case, dict)
            or set(case) != {"nodeid", "outcome"}
            or case["nodeid"] != node
            or case["outcome"] != "passed"
        ):
            raise ValueError("M3 requires every declared case to pass exactly once in order")
    identities = hashlib.sha256()
    for node in expected:
        identities.update(node.encode() + b"\0")
    return {
        "passed": len(expected),
        "failed": 0,
        "skipped": 0,
        "unexpected": 0,
        "exit_code": 0,
        "required_files": files,
        "report_sha256": hashlib.sha256(raw).hexdigest(),
        "report_bytes": len(raw),
        "ordered_case_identity_sha256": identities.hexdigest(),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--collection", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        collection_raw = _read_private_report(args.collection)
        try:
            collection = json.loads(
                collection_raw.decode("utf-8"), object_pairs_hook=_unique_object
            )
        except (UnicodeError, ValueError, RecursionError) as error:
            raise ValueError("M3 independent collection contains invalid JSON") from error
        if (
            not isinstance(collection, dict)
            or set(collection) != {"schema_version", "status", "collected"}
            or type(collection["schema_version"]) is not int
            or collection["schema_version"] != 1
            or collection["status"] != "collected_only"
            or not isinstance(collection["collected"], list)
        ):
            raise ValueError("M3 requires an actual independent collection document")
        summary = verify_pytest_result(args.report, collection["collected"])
        files = summary.pop("required_files")
        if not isinstance(files, list):
            raise ValueError("M3 verified summary requires its file inventory")
    except ValueError as error:
        print(json.dumps({"status": "failed", "reason": str(error)}))
        return 1
    # File names, raw parameter IDs and exception payloads remain in private originals.
    print(
        json.dumps(
            {
                "status": "software_report_verified",
                **summary,
                "required_file_count": len(files),
                "collection_sha256": hashlib.sha256(collection_raw).hexdigest(),
                "full_m3_acceptance_claimed": False,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
