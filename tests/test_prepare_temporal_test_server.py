"""The prerequisite cannot substitute a fake server or hide a startup failure."""

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from temporalio.testing import WorkflowEnvironment

from scripts import prepare_temporal_test_server as prerequisite


@pytest.mark.parametrize("failure", [None, "startup", "rpc"])
async def test_provisioning_requires_actual_start_rpc_shutdown_and_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    events: list[str] = []
    monkeypatch.setattr(prerequisite, "version", lambda _: "1.30.0")

    class Service:
        async def __aenter__(self) -> Any:
            events.append("enter")
            return self

        async def __aexit__(self, *_: Any) -> None:
            events.append("shutdown")

        async def get_current_time(self) -> datetime:
            events.append("rpc")
            if failure == "rpc":
                raise RuntimeError("failed RPC")
            return datetime.now(UTC)

    async def start(*, download_dest_dir: str) -> Service:
        events.append("start")
        if failure == "startup":
            raise RuntimeError("failed startup")
        binary = Path(download_dest_dir) / "temporal-test-server-sdk-python-1.30.0"
        binary.write_bytes(b"software fixture; not real gate proof")
        binary.chmod(0o700)
        return Service()

    monkeypatch.setattr(WorkflowEnvironment, "start_time_skipping", start)
    if failure:
        with pytest.raises(RuntimeError, match="failed"):
            await prerequisite.prepare(tmp_path)
        assert events.count("start") == 1
        if failure == "rpc":
            assert events[-1] == "shutdown"
    else:
        result = await prerequisite.prepare(tmp_path)
        assert events == ["start", "enter", "rpc", "shutdown"]
        assert (
            result["binary_sha256"]
            == hashlib.sha256(b"software fixture; not real gate proof").hexdigest()
        )
        assert result["automatic_retry"] is False


async def test_wrong_sdk_or_symlink_cache_fails_before_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(prerequisite, "version", lambda _: "1.31.0")
    with pytest.raises(RuntimeError, match="locked"):
        await prerequisite.prepare(tmp_path)
    monkeypatch.setattr(prerequisite, "version", lambda _: "1.30.0")
    (tmp_path / ".tools").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(RuntimeError, match="symlink"):
        await prerequisite.prepare(tmp_path)
