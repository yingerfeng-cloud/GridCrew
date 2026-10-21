"""Explicit private references to existing worker collectors; no credentials or IAM grants."""

import json
import os
import stat
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CollectorPurpose = Literal["model", "capability", "delivery"]


class WorkerCollectorConfigurationError(ValueError):
    pass


class CollectorReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    purpose: CollectorPurpose
    tenant_id: UUID
    service_identity_id: UUID
    version: Annotated[int, Field(strict=True, ge=1, le=2147483647)]

    @field_validator("tenant_id", "service_identity_id")
    @classmethod
    def non_nil(cls, value: UUID) -> UUID:
        if value.int == 0:
            raise ValueError("worker collector references must not be nil")
        return value


class WorkerCollectorManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    schema_version: Annotated[int, Field(strict=True, ge=1, le=1)] = 1
    collectors: tuple[CollectorReference, ...] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def unique_sources(self) -> Self:
        keys = {(entry.tenant_id, entry.purpose) for entry in self.collectors}
        if len(keys) != len(self.collectors):
            raise ValueError("worker collector references must be unique by tenant and purpose")
        return self

    def require(self, tenant_id: UUID, purpose: CollectorPurpose) -> CollectorReference:
        for entry in self.collectors:
            if (entry.tenant_id, entry.purpose) == (tenant_id, purpose):
                return entry
        raise WorkerCollectorConfigurationError(
            "Required worker collector reference is unavailable"
        )


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate private configuration field")
        result[name] = value
    return result


def load_worker_collectors(path: Path | None) -> WorkerCollectorManifest | None:
    if path is None:
        return None
    if path.suffix != ".json":
        raise WorkerCollectorConfigurationError("Worker collector references require private JSON")
    descriptor = None
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or info.st_size > 65536
        ):
            raise ValueError("private worker references are unavailable")
        raw = os.read(descriptor, 65537)
        if len(raw) > 65536:
            raise ValueError("private worker reference byte limit")
        return WorkerCollectorManifest.model_validate(
            json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        )
    except (OSError, ValueError, RecursionError):
        raise WorkerCollectorConfigurationError(
            "Invalid or unavailable private worker collector references"
        ) from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
