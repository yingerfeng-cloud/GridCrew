"""Private collector references, without identity lookup or account credential reads."""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_config.worker_collectors import (
    WorkerCollectorConfigurationError,
    load_worker_collectors,
)


def write_manifest(path: Path) -> dict[str, object]:
    body: dict[str, object] = {
        "collectors": [
            {
                "purpose": "model",
                "tenant_id": str(uuid4()),
                "service_identity_id": str(uuid4()),
                "version": 1,
            }
        ]
    }
    path.write_text(json.dumps(body))
    path.chmod(0o600)
    return body


def test_only_explicit_private_references_load(tmp_path: Path) -> None:
    assert load_worker_collectors(None) is None
    path = tmp_path / "worker.json"
    body = write_manifest(path)
    result = load_worker_collectors(path)
    assert result is not None and result.schema_version == 1
    assert result.model_dump(mode="json")["collectors"] == body["collectors"]
    first = result.collectors[0]
    assert result.require(first.tenant_id, "model") is first
    with pytest.raises(WorkerCollectorConfigurationError):
        result.require(uuid4(), "model")


@pytest.mark.parametrize(
    "change",
    [
        "empty",
        "duplicate",
        "unknown",
        "secret",
        "version_bool",
        "version_zero",
        "nil",
        "schema_bool",
        "json_duplicate",
        "deep",
    ],
)
def test_invalid_or_secret_bearing_reference_file_is_redacted(tmp_path: Path, change: str) -> None:
    path = tmp_path / "worker.json"
    write_manifest(path)
    body = json.loads(path.read_text())
    if change == "empty":
        body["collectors"] = []
    elif change == "duplicate":
        body["collectors"] *= 2
    elif change == "unknown":
        body["collectors"][0]["purpose"] = "unapproved-purpose"
    elif change == "secret":
        body["collectors"][0]["api_key"] = "dummy-private-field"
    elif change == "version_bool":
        body["collectors"][0]["version"] = True
    elif change == "version_zero":
        body["collectors"][0]["version"] = 0
    elif change == "nil":
        body["collectors"][0]["service_identity_id"] = "00000000-0000-0000-0000-000000000000"
    elif change == "schema_bool":
        body["schema_version"] = True
    path.write_text(json.dumps(body))
    if change == "json_duplicate":
        path.write_text('{"collectors":[],"collectors":[]}')
    elif change == "deep":
        path.write_text("[" * 2000 + "0" + "]" * 2000)
    with pytest.raises(WorkerCollectorConfigurationError) as error:
        load_worker_collectors(path)
    assert "dummy-private-field" not in str(error.value)
    assert "unapproved-purpose" not in str(error.value)


@pytest.mark.parametrize(
    "change", ["public", "symlink", "hardlink", "fifo", "suffix", "oversize", "missing"]
)
def test_unsafe_files_are_rejected_without_following_other_configuration(
    tmp_path: Path, change: str
) -> None:
    path = tmp_path / "worker.json"
    write_manifest(path)
    if change == "public":
        path.chmod(0o644)
    elif change == "symlink":
        other = tmp_path / "link.json"
        other.symlink_to(path)
        path = other
    elif change == "hardlink":
        os.link(path, tmp_path / "other.json")
    elif change == "fifo":
        path.unlink()
        os.mkfifo(path, 0o600)
    elif change == "suffix":
        path = path.with_suffix(".env")
    elif change == "oversize":
        path.write_bytes(b" " * 65537)
    else:
        path.unlink()
    with pytest.raises(WorkerCollectorConfigurationError):
        load_worker_collectors(path)
