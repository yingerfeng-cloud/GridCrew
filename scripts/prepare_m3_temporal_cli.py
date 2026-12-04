"""Verify, or explicitly fetch, the pinned local M3 recovery test tool. No server starts."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT / "docs/tasks/evidence/m3_s4_temporal_cli_1_8_3_20261015.json"


def prepare(*, download: bool) -> Path:
    pin = json.loads(PIN.read_text())
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        raise RuntimeError("This recovery tool pin currently supports macOS ARM64 only")
    binary = ROOT / ".tools/temporal-cli-1.8.3/temporal"
    if binary.exists():
        if hashlib.sha256(binary.read_bytes()).hexdigest() != pin["binary_sha256"]:
            raise RuntimeError(
                "Existing test binary differs from the pinned SHA; refusing overwrite"
            )
        return binary
    if not download:
        raise RuntimeError("Pinned test tool is absent; use --download to prepare it explicitly")
    url = pin["archive_url"]
    if (
        url
        != "https://github.com/temporalio/cli/releases/download/v1.8.3/temporal_cli_1.8.3_darwin_arm64.tar.gz"
    ):
        raise RuntimeError("Unexpected test-tool source")
    binary.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="m3-cli-", dir=binary.parent) as temporary:
        archive = Path(temporary) / "release.tar.gz"
        # Exact HTTPS upstream URL was checked above; arbitrary schemes are rejected.
        request = urllib.request.Request(url, headers={"User-Agent": "GridCrew-M3-verification"})  # noqa: S310
        total = 0
        digest = hashlib.sha256()
        with urllib.request.urlopen(request, timeout=30) as response, archive.open("wb") as out:  # noqa: S310
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > pin["archive_size"]:
                    raise RuntimeError("Test archive exceeds its pinned size")
                digest.update(chunk)
                out.write(chunk)
        if total != pin["archive_size"] or digest.hexdigest() != pin["archive_sha256"]:
            raise RuntimeError("Test archive differs from the official pinned digest")
        with tarfile.open(archive, "r:gz") as source:
            members = [m for m in source.getmembers() if m.name == "temporal" and m.isfile()]
            if len(members) != 1 or members[0].size > 150_000_000:
                raise RuntimeError("Unexpected test binary archive layout")
            stream = source.extractfile(members[0])
            if stream is None:
                raise RuntimeError("Test binary is missing")
            content = stream.read()
        if hashlib.sha256(content).hexdigest() != pin["binary_sha256"]:
            raise RuntimeError("Extracted test binary differs from its pin")
        staged = Path(temporary) / "temporal"
        staged.write_bytes(content)
        staged.chmod(0o755)
        staged.replace(binary)
    return binary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    prepare(download=args.download)
    print("Pinned M3 recovery test tool verified; no service started")


if __name__ == "__main__":
    main()
