"""M3 fixture groups must be complete before any source stack is created."""

from pathlib import Path

import pytest

from scripts.m2_verification_results import REQUIRED_FILES
from scripts.m3_database_support import DATABASE_MODULES
from scripts.m3_verification_inventory import HTTP_MODULES, integration_groups


def tree(root: Path) -> None:
    files = {"tests/integration/" + name for name in REQUIRED_FILES}
    files.update(DATABASE_MODULES)
    files.update(HTTP_MODULES)
    for name in files:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


def test_actual_source_inventory_routes_all_modules_without_overlap() -> None:
    root = Path(__file__).resolve().parents[1]
    groups = integration_groups(root)
    assert groups["m3_database"] == DATABASE_MODULES
    assert groups["m3_http"] == HTTP_MODULES
    assert all(
        "test_m3_" not in path
        for group, paths in groups.items()
        if not group.startswith("m3_")
        for path in paths
    )


@pytest.mark.parametrize("missing", [DATABASE_MODULES[0], HTTP_MODULES[0]])
def test_required_m3_module_cannot_disappear(tmp_path: Path, missing: str) -> None:
    tree(tmp_path)
    (tmp_path / missing).unlink()
    with pytest.raises(RuntimeError, match="missing or unregistered"):
        integration_groups(tmp_path)


def test_new_m3_module_requires_an_explicit_real_fixture_group(tmp_path: Path) -> None:
    tree(tmp_path)
    (tmp_path / "tests/integration/test_m3_new_required_gate.py").touch()
    with pytest.raises(RuntimeError, match="unregistered"):
        integration_groups(tmp_path)


def test_legacy_required_gate_still_cannot_disappear(tmp_path: Path) -> None:
    tree(tmp_path)
    (tmp_path / "tests/integration/test_m2_business_restore.py").unlink()
    with pytest.raises(RuntimeError, match="missing mandatory"):
        integration_groups(tmp_path)


def test_symlink_module_cannot_supply_coverage(tmp_path: Path) -> None:
    tree(tmp_path)
    path = tmp_path / HTTP_MODULES[0]
    path.unlink()
    outside = tmp_path / "outside.py"
    outside.touch()
    path.symlink_to(outside)
    with pytest.raises(RuntimeError, match="regular source"):
        integration_groups(tmp_path)
