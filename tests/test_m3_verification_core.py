"""Preflight must reject incomplete M3 coverage before service mutations."""

from pathlib import Path
from typing import cast

import pytest

from scripts import m3_verification_core as core
from scripts.m2_verification_core import PLATFORM_BROWSER_SPECS
from scripts.m2_verification_runner import SourceStack
from tests.test_m3_verification_inventory import tree


def complete_tree(root: Path) -> None:
    tree(root)
    for name in PLATFORM_BROWSER_SPECS:
        path = root / "tests/e2e" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


def test_current_complete_inventory_preserves_required_legacy_and_m3_groups() -> None:
    groups = core.required_source_groups(Path(__file__).resolve().parents[1])
    assert groups["m3_database"] and groups["m3_http"]
    assert all(
        len(groups[name]) == 1
        for name in ("platform_restore", "persistence_restore", "business_restore")
    )


@pytest.mark.parametrize(
    "kind", ["unregistered", "missing_http", "missing_browser", "missing_restore"]
)
def test_incomplete_inventory_never_reaches_a_service_or_database_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    complete_tree(tmp_path)
    if kind == "unregistered":
        (tmp_path / "tests/integration/test_m3_new_gate.py").touch()
    elif kind == "missing_http":
        (tmp_path / "tests/integration/test_m3_publication_protocol.py").unlink()
    elif kind == "missing_browser":
        (tmp_path / "tests/e2e/m1-login.spec.ts").unlink()
    else:
        (tmp_path / "tests/integration/test_m2_business_restore.py").unlink()
    monkeypatch.setattr(core, "ROOT", tmp_path)
    # Deliberately has no mutation methods: a late inventory check would fail
    # with AttributeError and this test would not accept it as a safe rejection.
    with pytest.raises(RuntimeError):
        core.source_core(cast(SourceStack, object()))
