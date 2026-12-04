"""Freeze actual code before Run start and reject code/dependency drift; no model calls."""

import json
from pathlib import Path

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_observers import (
    packaged_observer_code,
    packaged_observer_manifest,
    pinned_evaluation_rules,
)
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_contracts.evaluation_observers import EvaluationObserverCodePin
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_observers import install_package_ports


def test_actual_installed_manifest_covers_core_code_and_stable_sorted_dependencies() -> None:
    before = packaged_observer_code()
    assert packaged_observer_code() == before
    assert len(before.packages) == 10 and all(p.file_count > 0 for p in before.packages)
    assert len(before.model_dump_json().encode()) < 16384
    assert "observer_code" not in evaluation_rules().model_dump(mode="json")
    assert pinned_evaluation_rules().observer_code == before


@pytest.mark.parametrize("change", ["source", "resource", "dependency", "missing_dependency"])
def test_source_resource_and_installed_dependency_changes_cannot_reuse_a_pin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str
) -> None:
    f = install_package_ports(monkeypatch, tmp_path)
    before = packaged_observer_code()
    if change == "source":
        (f.roots["gridcrew_application"] / "__init__.py").write_text("# Changed source\n")
    elif change == "resource":
        (f.roots["gridcrew_application"] / "rules.json").write_text('{"assertion":"different"}')
    elif change == "dependency":
        f.versions["fixture-runtime"] = "2.0"
    else:
        del f.versions["fixture-runtime"]
    after = packaged_observer_code()
    assert after != before and after.checksum != before.checksum
    assert not any(d.distribution == "fixture-dev" for d in after.dependencies)
    assert any(
        d.distribution == "fixture-conditional" and d.version == "not_installed"
        for d in after.dependencies
    )


def test_source_inventory_excludes_credential_files_and_bytecode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f = install_package_ports(monkeypatch, tmp_path)
    root = f.roots["gridcrew_application"]
    before = packaged_observer_code()
    (root / ".env.m3").write_text("synthetic excluded marker; no actual credential")
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "not_source.json").write_text("excluded")
    assert packaged_observer_code() == before
    manifest = json.dumps(packaged_observer_manifest())
    assert "synthetic excluded marker" not in manifest and ".env.m3" not in manifest


@pytest.mark.parametrize("case", ["symlink", "oversize", "missing_package"])
def test_unreadable_or_unbounded_package_resources_fail_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: str
) -> None:
    f = install_package_ports(monkeypatch, tmp_path)
    root = f.roots["gridcrew_application"]
    if case == "symlink":
        outside = tmp_path / "outside.synthetic"
        outside.write_text("synthetic content that must never be followed")
        (root / "bad.py").symlink_to(outside)
    elif case == "oversize":
        (root / "large.py").write_bytes(b"x" * 4194305)
    else:
        del f.versions["gridcrew-application"]
    with pytest.raises(InvalidMutation):
        packaged_observer_code()


@pytest.mark.parametrize("case", ["checksum", "package_set", "dependency_duplicate"])
def test_caller_cannot_forge_or_drop_parts_of_the_manifest(case: str) -> None:
    pin = packaged_observer_code()
    body = pin.model_dump(mode="json")
    if case == "checksum":
        body["checksum"] = "0" * 64
    elif case == "package_set":
        body["packages"] = body["packages"][:-1]
    else:
        body["dependencies"].append(body["dependencies"][0])
    with pytest.raises(ValidationError):
        EvaluationObserverCodePin.model_validate(body)


def test_source_pin_checksum_binds_whole_manifest() -> None:
    pin = packaged_observer_code()
    assert payload_checksum(pin.model_dump(mode="json", exclude={"checksum"})) == pin.checksum
