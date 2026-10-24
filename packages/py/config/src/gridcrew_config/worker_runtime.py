"""Explicit private Worker role and asset references, never runtime authority.

The manifest loader reads only its selected JSON file. Metering directories and
model environment files are references: their dedicated loaders must verify the
actual assets. No reference is imported, executed, opened or treated as ready.
"""

import json
import os
import stat
from pathlib import Path
from typing import Annotated, Literal, NoReturn, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

type WorkerRole = Literal["agent", "tool", "artifact"]
MAX_MANIFEST_BYTES = 65536
_ERROR = "Invalid or unavailable private worker runtime references"


class WorkerRuntimeConfigurationError(ValueError):
    pass


def _path(value: object) -> Path:
    if not isinstance(value, (str, Path)):
        raise ValueError("A bounded absolute local asset reference is required")
    raw = str(value)
    path = Path(raw)
    if (
        not 1 <= len(raw.encode("utf-8")) <= 4096
        or any(ord(char) < 32 or ord(char) == 127 for char in raw)
        or not path.is_absolute()
        or path == Path("/")
        or raw.startswith("//")
        or str(path) != raw
        or ".." in path.parts
        or len(path.parts) > 64
    ):
        raise ValueError("A bounded absolute local asset reference is required")
    return path


class MeteringAssetDirectoryReference(BaseModel):
    """Expected local asset pin; validation here does not establish its contents."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    directory: Path = Field(repr=False)
    checksum: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

    @field_validator("directory", mode="before")
    @classmethod
    def local_directory_reference(cls, value: object) -> Path:
        return _path(value)


class _WorkerRuntimeReferences(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    tenant_id: UUID
    role: WorkerRole
    model_env_file: Path | None = Field(default=None, repr=False)

    @field_validator("tenant_id")
    @classmethod
    def real_tenant_reference(cls, value: UUID) -> UUID:
        if value.int == 0:
            raise ValueError("Worker runtime needs a concrete tenant reference")
        return value

    @field_validator("model_env_file", mode="before")
    @classmethod
    def explicit_model_environment(cls, value: object) -> Path | None:
        return None if value is None else _path(value)

    @model_validator(mode="after")
    def role_assets(self) -> Self:
        if self.role != "agent" and self.model_env_file is not None:
            raise ValueError("Only the Agent role can reference model credentials")
        return self


class WorkerRuntimeManifest(_WorkerRuntimeReferences):
    schema_version: Annotated[int, Field(strict=True, ge=1, le=1)] = 1
    metering_assets: MeteringAssetDirectoryReference = Field(repr=False)


class ReferenceWorkerRuntimeManifest(_WorkerRuntimeReferences):
    """Explicit new mode references; the default loader cannot select this schema."""

    schema_version: Annotated[int, Field(strict=True, ge=2, le=2)]
    input_verification: Literal["observed_usage_reference_v2"]
    metering_assets: MeteringAssetDirectoryReference | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def explicit_agent_environment(self) -> Self:
        if self.role == "agent" and self.model_env_file is None:
            raise ValueError("Usage-based Agent needs an explicit model environment reference")
        return self


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate runtime configuration member")
        result[key] = value
    return result


def _nonfinite(_: str) -> NoReturn:
    raise ValueError("Non-finite runtime configuration member")


def _document(raw: bytes) -> object:
    value: object = json.loads(
        raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_nonfinite
    )
    pending = [(value, 0)]
    nodes = 0
    while pending:
        item, depth = pending.pop()
        nodes += 1
        if nodes > 128 or depth > 4:
            raise ValueError("Runtime configuration shape exceeds its bound")
        if isinstance(item, dict):
            for key in item:
                str(key).encode("utf-8")
            pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
        elif isinstance(item, str):
            item.encode("utf-8")
    return value


def _open_manifest(path: Path) -> int:
    # Descriptor-relative traversal rejects symlinks in parent components too,
    # including replacement races between a path check and the final open.
    directory = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in path.parts[1:-1]:
            child = os.open(
                component,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=directory,
            )
            os.close(directory)
            directory = child
        return os.open(
            path.name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory,
        )
    finally:
        os.close(directory)


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def load_worker_runtime(path: Path | None, expected_role: WorkerRole) -> WorkerRuntimeManifest:
    """Read one explicit role manifest; never inspect its referenced asset files."""
    return _load_runtime(path, expected_role, WorkerRuntimeManifest)


def load_reference_worker_runtime(
    path: Path | None, expected_role: WorkerRole, *, enabled: bool = False
) -> ReferenceWorkerRuntimeManifest:
    if enabled is not True:
        raise WorkerRuntimeConfigurationError("Usage-based worker runtime is disabled")
    return _load_runtime(path, expected_role, ReferenceWorkerRuntimeManifest)


def _load_runtime[Manifest: _WorkerRuntimeReferences](
    path: Path | None, expected_role: WorkerRole, manifest_type: type[Manifest]
) -> Manifest:
    descriptor = None
    try:
        selected = _path(path)
        if selected.suffix != ".json" or expected_role not in {"agent", "tool", "artifact"}:
            raise ValueError("Explicit runtime role JSON is required")
        descriptor = _open_manifest(selected)
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.getuid()
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_nlink != 1
            or not 1 <= before.st_size <= MAX_MANIFEST_BYTES
        ):
            raise ValueError("Private runtime file is unavailable")
        raw = os.read(descriptor, MAX_MANIFEST_BYTES + 1)
        after = os.fstat(descriptor)
        if len(raw) != before.st_size or _stamp(before) != _stamp(after):
            raise ValueError("Private runtime file changed while reading")
        manifest = manifest_type.model_validate(_document(raw))
        if manifest.role != expected_role:
            raise ValueError("Runtime manifest belongs to another Worker role")
        return manifest
    except (OSError, ValueError, TypeError, RecursionError):
        raise WorkerRuntimeConfigurationError(_ERROR) from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
