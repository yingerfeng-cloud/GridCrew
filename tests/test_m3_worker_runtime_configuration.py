"""Private role references; no real credentials, runtime, database or model assets."""

import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_config import Settings
from gridcrew_config.worker_runtime import (
    MAX_MANIFEST_BYTES,
    WorkerRole,
    WorkerRuntimeConfigurationError,
    load_worker_runtime,
)
from pydantic import ValidationError


def write_manifest(path: Path, role: WorkerRole = "agent") -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": 1,
        "tenant_id": str(uuid4()),
        "role": role,
        "metering_assets": {
            "directory": str(path.parent / "missing-metering-assets"),
            "checksum": "a" * 64,
        },
    }
    path.write_text(json.dumps(body))
    path.chmod(0o600)
    return body


@pytest.mark.parametrize("role", ["agent", "tool", "artifact"])
def test_only_exact_role_and_explicit_private_references_load(
    tmp_path: Path, role: WorkerRole
) -> None:
    path = tmp_path / "runtime.json"
    body = write_manifest(path, role)
    manifest = load_worker_runtime(path, role)
    assert manifest.role == role and str(manifest.tenant_id) == body["tenant_id"]
    assert manifest.metering_assets.directory == tmp_path / "missing-metering-assets"
    assert manifest.metering_assets.checksum == "a" * 64
    assert manifest.model_env_file is None
    assert not manifest.metering_assets.directory.exists()
    assert "missing-metering-assets" not in repr(manifest)
    with pytest.raises(ValidationError):
        manifest.role = "tool"


def test_agent_model_file_is_only_an_explicit_reference(tmp_path: Path) -> None:
    path = tmp_path / "runtime.json"
    body = write_manifest(path)
    model_file = tmp_path / "private-model-environment"
    body["model_env_file"] = str(model_file)
    path.write_text(json.dumps(body))
    manifest = load_worker_runtime(path, "agent")
    assert manifest.model_env_file == model_file
    assert not model_file.exists()
    assert str(model_file) not in repr(manifest)


@pytest.mark.parametrize("role", ["tool", "artifact"])
def test_tool_and_artifact_cannot_reference_model_credentials(
    tmp_path: Path, role: WorkerRole
) -> None:
    path = tmp_path / "runtime.json"
    body = write_manifest(path, role)
    body["model_env_file"] = str(tmp_path / "private-model-environment")
    path.write_text(json.dumps(body))
    with pytest.raises(WorkerRuntimeConfigurationError):
        load_worker_runtime(path, role)


@pytest.mark.parametrize(
    "change",
    [
        "nil_tenant",
        "missing_tenant",
        "tenant_type",
        "wrong_role",
        "unknown_role",
        "role_type",
        "schema_bool",
        "schema_zero",
        "schema_future",
        "missing_assets",
        "checksum_short",
        "checksum_upper",
        "checksum_type",
        "unknown_top",
        "unknown_asset",
        "module",
        "enablement",
    ],
)
def test_schema_rejects_ambiguous_or_executable_fields_without_echoing_inputs(
    tmp_path: Path, change: str
) -> None:
    path = tmp_path / "runtime.json"
    body = write_manifest(path)
    if change == "nil_tenant":
        body["tenant_id"] = "00000000-0000-0000-0000-000000000000"
    elif change == "missing_tenant":
        del body["tenant_id"]
    elif change == "tenant_type":
        body["tenant_id"] = 1
    elif change == "wrong_role":
        body["role"] = "tool"
    elif change == "unknown_role":
        body["role"] = "private-role-value"
    elif change == "role_type":
        body["role"] = True
    elif change.startswith("schema_"):
        body["schema_version"] = {
            "schema_bool": True,
            "schema_zero": 0,
            "schema_future": 2,
        }[change]
    elif change == "missing_assets":
        del body["metering_assets"]
    elif change.startswith("checksum_"):
        body["metering_assets"]["checksum"] = {
            "checksum_short": "private-checksum-value",
            "checksum_upper": "A" * 64,
            "checksum_type": 1,
        }[change]
    elif change == "unknown_asset":
        body["metering_assets"]["api_key"] = "private-key-value"
    else:
        body[
            "api_key"
            if change == "unknown_top"
            else "module"
            if change == "module"
            else "calls_enabled"
        ] = "private-key-value"
    path.write_text(json.dumps(body))
    with pytest.raises(WorkerRuntimeConfigurationError) as error:
        load_worker_runtime(path, "agent")
    assert str(error.value) == "Invalid or unavailable private worker runtime references"
    assert error.value.__cause__ is None
    assert "private-" not in str(error.value)


@pytest.mark.parametrize("field", ["directory", "model_env_file"])
@pytest.mark.parametrize(
    "value",
    [
        "relative/private-value",
        "~/private-value",
        "file:///private-value",
        "https://private-value",
        "/private-value/../other",
        "/private-value/./other",
        "/private-value//other",
        "/private-value/other/",
        "//private-value/other",
        "/private-value\nother",
        "/private-value\x00other",
        "/private-value\x7fother",
        "/",
        "",
        "a" * 4097,
        "/" + "a/" * 64 + "b",
        True,
        [],
    ],
)
def test_asset_paths_require_bounded_canonical_absolute_local_shape(
    tmp_path: Path, field: str, value: object
) -> None:
    path = tmp_path / "runtime.json"
    body = write_manifest(path)
    if field == "directory":
        body["metering_assets"][field] = value
    else:
        body[field] = value
    path.write_text(json.dumps(body))
    with pytest.raises(WorkerRuntimeConfigurationError) as error:
        load_worker_runtime(path, "agent")
    assert "private-value" not in str(error.value)


@pytest.mark.parametrize(
    "raw",
    [
        b'{"role":"agent","role":"tool"}',
        b'{"metering_assets":{"checksum":"a","checksum":"b"}}',
        b'{"role":NaN}',
        b'{"role":Infinity}',
        b'{"role":-Infinity}',
        b'{"role":"\xff"}',
        b'{"role":"\\ud800"}',
        b"[" * 2000 + b"0" + b"]" * 2000,
        b"[" + b"0," * 128 + b"0]",
        b"[]",
        b"null",
        b"",
    ],
)
def test_duplicate_nonfinite_malformed_and_unbounded_json_are_rejected(
    tmp_path: Path, raw: bytes
) -> None:
    path = tmp_path / "runtime.json"
    path.write_bytes(raw)
    path.chmod(0o600)
    with pytest.raises(WorkerRuntimeConfigurationError):
        load_worker_runtime(path, "agent")


@pytest.mark.parametrize(
    "change",
    [
        "public",
        "symlink",
        "parent_symlink",
        "hardlink",
        "fifo",
        "directory",
        "suffix",
        "oversize",
        "missing",
    ],
)
def test_nonprivate_or_nonregular_manifest_is_rejected_without_following_links(
    tmp_path: Path, change: str
) -> None:
    path = tmp_path / "runtime.json"
    write_manifest(path)
    if change == "public":
        path.chmod(0o644)
    elif change == "symlink":
        other = tmp_path / "link.json"
        other.symlink_to(path)
        path = other
    elif change == "parent_symlink":
        directory = tmp_path / "real"
        directory.mkdir()
        path.rename(directory / path.name)
        link = tmp_path / "linked"
        link.symlink_to(directory, target_is_directory=True)
        path = link / path.name
    elif change == "hardlink":
        os.link(path, tmp_path / "other.json")
    elif change == "fifo":
        path.unlink()
        os.mkfifo(path, 0o600)
    elif change == "directory":
        path.unlink()
        path.mkdir()
    elif change == "suffix":
        other = path.with_suffix(".env")
        path.rename(other)
        path = other
    elif change == "oversize":
        path.write_bytes(b" " * (MAX_MANIFEST_BYTES + 1))
    else:
        path.unlink()
    with pytest.raises(WorkerRuntimeConfigurationError):
        load_worker_runtime(path, "agent")


def test_missing_runtime_path_has_no_implicit_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    write_manifest(tmp_path / "worker-runtime.json")
    monkeypatch.setenv("GRIDCREW_WORKER_RUNTIME_PATH", str(tmp_path / "worker-runtime.json"))
    with pytest.raises(WorkerRuntimeConfigurationError):
        load_worker_runtime(None, "agent")


def test_manifest_mutation_during_read_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "runtime.json"
    write_manifest(path)
    read_original = os.read

    def read_then_change(descriptor: int, limit: int) -> bytes:
        raw = read_original(descriptor, limit)
        path.chmod(0o400)
        return raw

    monkeypatch.setattr(os, "read", read_then_change)
    with pytest.raises(WorkerRuntimeConfigurationError):
        load_worker_runtime(path, "agent")


def test_referenced_assets_are_not_opened_or_probed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "runtime.json"
    body = write_manifest(path)
    body["model_env_file"] = str(tmp_path / "must-not-be-read.env")
    path.write_text(json.dumps(body))
    open_original = os.open
    opened = []

    def open_recorded(file: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        opened.append(str(file))
        return open_original(file, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_recorded)
    result = load_worker_runtime(path, "agent")
    assert result.model_env_file is not None
    assert opened[-1] == "runtime.json"
    assert not any(
        "must-not-be-read" in item or "missing-metering-assets" in item for item in opened
    )


def test_settings_exposes_only_explicit_hidden_runtime_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    values: dict[str, Any] = {
        "database_url": "postgresql+asyncpg://unit/unit",
        "s3_access_key": "unit",
        "s3_secret_key": "unit",
    }
    default = Settings.model_validate(values)
    assert default.worker_runtime_path is None and default.runtime_profile == "core"
    path = tmp_path / "private-runtime.json"
    monkeypatch.setenv("GRIDCREW_WORKER_RUNTIME_PATH", str(path))
    configured = Settings(**values)
    assert configured.worker_runtime_path == path
    assert str(path) not in repr(configured)


def test_manifest_from_another_operating_system_owner_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "runtime.json"
    write_manifest(path)
    different_uid = os.getuid() + 1
    monkeypatch.setattr(os, "getuid", lambda: different_uid)
    with pytest.raises(WorkerRuntimeConfigurationError):
        load_worker_runtime(path, "agent")


@pytest.mark.parametrize("path", [Path("runtime.json"), Path("/"), Path("//private/runtime.json")])
def test_manifest_reference_requires_canonical_absolute_local_shape(path: Path) -> None:
    with pytest.raises(WorkerRuntimeConfigurationError):
        load_worker_runtime(path, "agent")
