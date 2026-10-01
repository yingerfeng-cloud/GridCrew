"""Provision the SDK's real time-skipping dependency before running test cases.

Use only the locked SDK's official downloader and its default compatible binary.
No borrowed cache, alternative server, retry, skipped case or business data.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from importlib.metadata import version
from pathlib import Path

from temporalio.testing import WorkflowEnvironment

ROOT = Path(__file__).resolve().parents[1]


async def prepare(root: Path = ROOT) -> dict[str, str | int | bool]:
    sdk_version = version("temporalio")
    if sdk_version != "1.30.0":
        raise RuntimeError("time-skipping prerequisite requires the locked Temporal SDK")
    directory = root / ".tools/temporal-test-server"
    if directory.is_symlink() or (root / ".tools").is_symlink():
        raise RuntimeError("time-skipping prerequisite refuses a symlink cache")
    directory.mkdir(parents=True, exist_ok=True)
    binary = directory / f"temporal-test-server-sdk-python-{sdk_version}"
    # Bound dependency provisioning independently of the full software gate.
    async with asyncio.timeout(120):
        async with await WorkflowEnvironment.start_time_skipping(
            download_dest_dir=str(directory.resolve())
        ) as service:
            await service.get_current_time()
    if binary.is_symlink() or not binary.is_file() or not binary.stat().st_mode & 0o111:
        raise RuntimeError("official time-skipping prerequisite binary was not installed")
    return {
        "sdk_version": sdk_version,
        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "binary_bytes": binary.stat().st_size,
        "real_server_started_rpc_and_shutdown": True,
        "automatic_retry": False,
    }


def main() -> int:
    try:
        print(json.dumps(asyncio.run(prepare()), sort_keys=True), flush=True)
        return 0
    except Exception as error:
        print(f"official time-skipping prerequisite failed ({type(error).__name__}); no retry")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
