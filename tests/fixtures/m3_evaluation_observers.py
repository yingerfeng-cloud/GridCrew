"""Synthetic installed-package/metadata ports; no real credentials or runtime claim."""

from dataclasses import dataclass
from importlib import metadata, resources
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from gridcrew_application import evaluation_observers as observers
from gridcrew_contracts.evaluation_observers import OBSERVER_PACKAGES, EvaluationObserverCodePin
from gridcrew_domain.assembly import payload_checksum


def changed_pin(pin: EvaluationObserverCodePin) -> EvaluationObserverCodePin:
    body = pin.model_dump(mode="json", exclude={"checksum"})
    body["packages"][0]["source_checksum"] = "f" * 64
    return EvaluationObserverCodePin.model_validate({**body, "checksum": payload_checksum(body)})


@dataclass
class PackagePorts:
    roots: dict[str, Path]
    versions: dict[str, str]

    def distribution(self, name: str) -> Any:
        if name not in self.versions:
            raise metadata.PackageNotFoundError(name)
        return SimpleNamespace(
            version=self.versions[name],
            requires=(
                [
                    "fixture-runtime>=1",
                    "fixture-dev; extra == 'dev'",
                    "fixture-conditional; sys_platform == 'win32'",
                ]
                if name == "gridcrew-application"
                else []
            ),
        )


def install_package_ports(monkeypatch: pytest.MonkeyPatch, root: Path) -> PackagePorts:
    roots = {}
    versions = {"fixture-runtime": "1.0"}
    for name in OBSERVER_PACKAGES:
        location = root / name
        location.mkdir()
        (location / "__init__.py").write_text("# Explicit package port\n")
        roots[name] = location
        versions[name.replace("_", "-")] = "0.0.0"
    f = PackagePorts(roots, versions)
    monkeypatch.setattr(
        observers, "resources", SimpleNamespace(files=lambda n: roots[n], abc=resources.abc)
    )
    monkeypatch.setattr(
        observers,
        "metadata",
        SimpleNamespace(
            distribution=f.distribution,
            version=lambda n: f.distribution(n).version,
            PackageNotFoundError=metadata.PackageNotFoundError,
        ),
    )
    return f
