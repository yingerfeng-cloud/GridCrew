"""Import explicit private native billing JSON pages; no HTTP or charge confirmation.

The caller supplies a private manifest and its sibling JSON pages. The immutable archive
stays under this checkout's ignored .tools directory. Exit zero means a complete source
archive, never supplier authenticity, a confirmed bill or a released budget reservation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID

from gridcrew_contracts.json_values import decode_json
from gridcrew_model_gateway.billing_sources import (
    MAX_PAGE_BYTES,
    MAX_PAGES,
    BillingSourcePage,
    BillingSourceScope,
    Provider,
    billing_source_summary,
    decode_billing_page,
)

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PROFILE = "gridcrew.model.private-billing-import.v1"
MAX_TOTAL_BYTES = 16777216


def _regular_private_file(path: Path, limit: int) -> bytes:
    path = path.absolute()
    if (
        path.suffix != ".json"
        or path.name.startswith(".")
        or any(parent.is_symlink() for parent in (path, *path.parents))
    ):
        raise ValueError("billing.private_regular_source_required")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.getuid()
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_nlink != 1
            or not 1 <= before.st_size <= limit
        ):
            raise ValueError("billing.private_regular_source_required")
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        if len(raw) != before.st_size or (before.st_size, before.st_mtime_ns) != (
            after.st_size,
            after.st_mtime_ns,
        ):
            raise ValueError("billing.source_changed_while_reading")
    return raw


def _write(directory: int, name: str, raw: bytes) -> None:
    descriptor = os.open(
        name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
    )
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def import_source(manifest_path: Path, output_dir: Path, *, root: Path = ROOT) -> Path:
    manifest_raw = _regular_private_file(manifest_path, 32768)
    value = decode_json(manifest_raw)
    if (
        not isinstance(value, dict)
        or set(value)
        != {
            "profile",
            "provider",
            "account_id",
            "product_code",
            "billing_cycle",
            "tenant_id",
            "organization_id",
            "workspace_id",
            "pages",
        }
        or value["profile"] != MANIFEST_PROFILE
    ):
        raise ValueError("billing.invalid_manifest")
    identities = {}
    for key in ("tenant_id", "organization_id", "workspace_id"):
        item = value[key]
        if not isinstance(item, str):
            raise ValueError("billing.invalid_manifest_scope")
        identity = UUID(item)
        if identity.int == 0:
            raise ValueError("billing.invalid_manifest_scope")
        identities[key] = str(identity)
    source_fields = ("provider", "account_id", "product_code", "billing_cycle")
    if any(not isinstance(value[key], str) for key in source_fields):
        raise ValueError("billing.invalid_manifest_scope")
    scope = BillingSourceScope(
        cast(Provider, value["provider"]),
        cast(str, value["account_id"]),
        cast(str, value["product_code"]),
        cast(str, value["billing_cycle"]),
    )
    entries = value["pages"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_PAGES:
        raise ValueError("billing.invalid_manifest_pages")
    bodies: list[bytes] = []
    pages: list[BillingSourcePage] = []
    seen: set[str] = set()
    total_bytes = 0
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"file", "request_cursor"}:
            raise ValueError("billing.invalid_manifest_page")
        name, cursor = entry["file"], entry["request_cursor"]
        if (
            not isinstance(name, str)
            or Path(name).name != name
            or name.startswith(".")
            or Path(name).suffix != ".json"
            or name in seen
            or not isinstance(cursor, str)
        ):
            raise ValueError("billing.invalid_manifest_page")
        seen.add(name)
        raw = _regular_private_file(manifest_path.absolute().parent / name, MAX_PAGE_BYTES)
        total_bytes += len(raw)
        if total_bytes > MAX_TOTAL_BYTES:
            raise ValueError("billing.batch_size_limit")
        pages.append(decode_billing_page(raw, scope, request_cursor=cursor))
        bodies.append(raw)
    summary = billing_source_summary(tuple(pages))
    summary.update(
        scope=identities,
        imported_at=datetime.now(UTC).isoformat(),
        input_manifest_profile=MANIFEST_PROFILE,
        input_manifest_checksum=hashlib.sha256(manifest_raw).hexdigest(),
        network_requests=0,
        model_generation_requests=0,
    )
    target = output_dir.absolute()
    if (
        ".." in target.parts
        or any(parent.is_symlink() for parent in (target, *target.parents))
        or not target.is_relative_to((root / ".tools").absolute())
        or target == (root / ".tools").absolute()
        or not target.parent.is_dir()
    ):
        raise ValueError("billing.new_private_ignored_output_required")
    target.mkdir(mode=0o700)
    directory = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("billing.new_private_ignored_output_required")
        _write(directory, "manifest.bin", manifest_raw)
        for index, raw in enumerate(bodies, 1):
            _write(directory, f"page-{index:04}.bin", raw)
        _write(
            directory,
            "summary.json",
            (json.dumps(summary, ensure_ascii=False, indent=2) + "\n").encode(),
        )
        os.fsync(directory)
        _write(directory, "complete.pending", b'{"status":"source_archived_billing_unverified"}\n')
        # Publish the marker only after its bytes have been flushed successfully.
        # A failed marker write leaves a pending file, never a completed archive.
        os.rename("complete.pending", "complete.json", src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        os.close(directory)
    return target / "summary.json"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        summary = import_source(args.manifest, args.output_dir)
    except (OSError, ValueError):
        print(
            json.dumps({"reason_code": "billing.local_import_rejected", "billing_verified": False})
        )
        return 2
    print(
        json.dumps(
            {
                "reason_code": "billing.source_archived",
                "summary_path": str(summary),
                "billing_verified": False,
                "model_generation_requests": 0,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
