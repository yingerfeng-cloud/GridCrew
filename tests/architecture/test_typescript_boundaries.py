"""Validate declared TypeScript workspace dependency directions."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def package_dependencies(path: Path) -> set[str]:
    package = json.loads(path.read_text(encoding="utf-8"))
    return set(package.get("dependencies", {})) | set(package.get("devDependencies", {}))


def test_ui_does_not_depend_on_web() -> None:
    dependencies = package_dependencies(ROOT / "packages/ts/ui/package.json")
    assert "@gridcrew/web" not in dependencies


def test_contracts_are_framework_neutral() -> None:
    dependencies = package_dependencies(ROOT / "packages/ts/contracts/package.json")
    assert dependencies.isdisjoint({"antd", "react", "react-dom", "react-router"})


def test_web_uses_only_approved_internal_packages() -> None:
    dependencies = package_dependencies(ROOT / "apps/web/package.json")
    internal = {name for name in dependencies if name.startswith("@gridcrew/")}
    assert internal <= {"@gridcrew/config", "@gridcrew/contracts", "@gridcrew/ui"}
