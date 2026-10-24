"""Fingerprint installed implementation resources without reading credentials or sending work."""

import hashlib
import platform
import re
import sys
from collections.abc import Callable
from importlib import metadata, resources
from pathlib import Path

from gridcrew_contracts.evaluation_observers import (
    OBSERVER_PACKAGES,
    EvaluationObserverCodePin,
)
from gridcrew_contracts.evaluation_suites import FrozenEvaluationRules
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation

EvaluationRuleReader = Callable[[], FrozenEvaluationRules]


def _package_entries(root: resources.abc.Traversable) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    total = 0

    def scan(node: resources.abc.Traversable, prefix: str = "", depth: int = 0) -> None:
        nonlocal total
        if depth > 16:
            raise InvalidMutation("Observer resource directory exceeds its depth bound")
        for item in sorted(node.iterdir(), key=lambda value: value.name):
            if isinstance(item, Path) and item.is_symlink():
                raise InvalidMutation("Observer package resources cannot follow symlinks")
            relative = prefix + item.name
            if item.is_dir() and item.name != "__pycache__":
                scan(item, relative + "/", depth + 1)
            elif item.is_file() and item.name.endswith((".py", ".json")):
                if len(entries) >= 2048:
                    raise InvalidMutation("Observer package resource count exceeds its bound")
                with item.open("rb") as source:
                    raw = source.read(4194305)
                total += len(raw)
                if len(raw) > 4194304 or total > 67108864:
                    raise InvalidMutation("Observer package resource bytes exceed their bound")
                entries.append(
                    {"path": relative, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                )

    scan(root)
    return entries


def _distribution(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def packaged_observer_manifest() -> dict[str, object]:
    """Expose only package file digests and distribution metadata, never environment values.

    Other deployment components, tokenizer assets, remote model versions and
    actual source/permission/cost qualification remain independently required.
    Filesystem access is limited to these exact installed package resource roots.
    """
    packages = []
    pending = {_distribution(name) for name in OBSERVER_PACKAGES}
    dependencies: dict[str, str] = {}
    try:
        for name in OBSERVER_PACKAGES:
            entries = _package_entries(resources.files(name))
            packages.append(
                {
                    "package": name,
                    "version": metadata.version(_distribution(name)),
                    "file_count": len(entries),
                    "source_checksum": payload_checksum(entries),
                    "files": entries,
                }
            )
        # Runtime dependency declarations only; optional extra dependency groups
        # are not silently activated. Platform-conditional absence is explicit.
        while pending:
            name = pending.pop()
            if name in dependencies:
                continue
            if len(dependencies) >= 512:
                raise InvalidMutation("Observer dependency manifest exceeds its bound")
            try:
                distribution = metadata.distribution(name)
            except metadata.PackageNotFoundError:
                dependencies[name] = "not_installed"
                continue
            dependencies[name] = distribution.version
            for requirement in distribution.requires or ():
                head, _, marker = requirement.partition(";")
                if re.search(r"\bextra\b", marker):
                    continue
                match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9_.-]*)", head)
                if match:
                    pending.add(_distribution(match[1]))
    except (ModuleNotFoundError, metadata.PackageNotFoundError, OSError) as error:
        raise InvalidMutation(
            "The installed core observer implementation cannot be fingerprinted"
        ) from error
    return {
        "packages": packages,
        "dependencies": [
            {"distribution": k, "version": v} for k, v in sorted(dependencies.items())
        ],
    }


def packaged_observer_code() -> EvaluationObserverCodePin:
    manifest = packaged_observer_manifest()
    packages = manifest["packages"]
    assert isinstance(packages, list)
    payload = {
        "profile": "gridcrew.evaluation.core-observer-code.v1",
        "coverage": "core_source_and_installed_dependency_metadata",
        "python_version": platform.python_version(),
        "implementation": sys.implementation.name,
        "platform": sys.platform,
        "architecture": platform.machine(),
        "packages": [{k: v for k, v in p.items() if k != "files"} for p in packages],
        "dependencies": manifest["dependencies"],
    }
    return EvaluationObserverCodePin.model_validate(
        {**payload, "checksum": payload_checksum(payload)}
    )


def pinned_evaluation_rules(*, usage_based: bool = False) -> FrozenEvaluationRules:
    from gridcrew_application.evaluation_rules import evaluation_rules

    return evaluation_rules(packaged_observer_code(), usage_based=usage_based)
