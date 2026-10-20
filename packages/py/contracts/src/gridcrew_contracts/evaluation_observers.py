"""Core observer code pins; neither remote model weights nor runtime qualification."""

import hashlib
import json
from typing import Literal, Self

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract

OBSERVER_PACKAGES = (
    "gridcrew_agent_runtime",
    "gridcrew_application",
    "gridcrew_config",
    "gridcrew_contracts",
    "gridcrew_domain",
    "gridcrew_model_gateway",
    "gridcrew_object_store",
    "gridcrew_persistence",
    "gridcrew_temporal_workflows",
    "gridcrew_tool_gateway",
)


class EvaluationObserverPackage(FrozenContract):
    package: str = Field(pattern=r"^gridcrew_[a-z_]+$", max_length=64)
    version: str = Field(min_length=1, max_length=128)
    file_count: int = Field(strict=True, ge=1, le=2048)
    source_checksum: Checksum


class EvaluationObserverDependency(FrozenContract):
    distribution: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]*$", max_length=128)
    version: str = Field(min_length=1, max_length=128)


class EvaluationObserverCodePin(FrozenContract):
    profile: Literal["gridcrew.evaluation.core-observer-code.v1"] = (
        "gridcrew.evaluation.core-observer-code.v1"
    )
    coverage: Literal["core_source_and_installed_dependency_metadata"] = (
        "core_source_and_installed_dependency_metadata"
    )
    python_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$", max_length=32)
    implementation: str = Field(min_length=1, max_length=32)
    platform: str = Field(min_length=1, max_length=32)
    architecture: str = Field(min_length=1, max_length=32)
    packages: tuple[EvaluationObserverPackage, ...] = Field(min_length=10, max_length=10)
    dependencies: tuple[EvaluationObserverDependency, ...] = Field(min_length=1, max_length=512)
    checksum: Checksum

    @model_validator(mode="after")
    def original_manifest(self) -> Self:
        names = tuple(p.package for p in self.packages)
        deps = tuple(d.distribution for d in self.dependencies)
        if names != OBSERVER_PACKAGES or deps != tuple(sorted(set(deps))):
            raise ValueError(
                "Observer pin requires every exact core package and unique sorted dependencies"
            )
        raw = json.dumps(
            self.model_dump(mode="json", exclude={"checksum"}),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
        if hashlib.sha256(raw).hexdigest() != self.checksum:
            raise ValueError("Observer pin differs from its canonical source manifest")
        return self
