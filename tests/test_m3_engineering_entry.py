"""The engineering entry consumes actual shard report vocabulary and fails closed."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts import verify_m3_engineering as entry
from scripts.m2_verification_runner import SourceStack


def test_engineering_receipt_separates_release_qualification_from_four_candidate_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    metadata = {"head": "test-head", "source_head": "test-head", "files": {}}
    monkeypatch.setattr(entry, "installed_metadata", lambda _: metadata)
    stack = Mock(project="fixture", directory=tmp_path, results=[])
    monkeypatch.setattr(entry, "new_stack", lambda: stack)
    for name in (
        "pinned_environment",
        "docker_resource_inventory",
        "quality",
        "source_core",
        "platform_restore",
        "execution_restore",
        "verify_preexisting_resources",
        "source_inventory",
    ):
        monkeypatch.setattr(entry, name, Mock(return_value={}))

    receipt = entry.installed_gate(tmp_path)
    assert json.loads((tmp_path / "engineering-results.json").read_text()) == receipt
    assert "qualified_candidate_for_first_publication" in receipt["remaining_business_gates"]
    assert "second_qualified_version_for_canary_and_rollback" in receipt["remaining_business_gates"]
    assert "real_720" not in receipt["remaining_business_gates"]
    assert receipt["four_candidate_coverage"] == {"target_case_runs": 720, "status": "not_assessed"}
    assert (entry.ROOT / receipt["business_acceptance_plan"]).is_file()
    assert receipt["s7_implementation_gate_passed"] is False
    assert receipt["full_M3_acceptance"] is False


def test_owned_stack_output_uses_physical_paths_even_when_temp_root_is_an_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    physical = tmp_path / "physical"
    physical.mkdir(mode=0o700)
    (physical / "source.env").write_text("fixture-only\n")
    alias = tmp_path / "alias"
    alias.symlink_to(physical, target_is_directory=True)
    stack = cast(SourceStack, SimpleNamespace(directory=alias, env_file=alias / "source.env"))
    monkeypatch.setattr(entry, "SourceStack", lambda: stack)
    actual = entry.new_stack()
    assert actual.directory == physical.resolve()
    assert actual.env_file == physical.resolve() / "source.env"
    assert not any(p.is_symlink() for p in (actual.directory, *actual.directory.parents))


class QualityStack:
    def __init__(self, directory: Path, report: dict[str, Any]) -> None:
        self.directory = directory
        self.report = report
        self.labels: list[str] = []

    def run(self, label: str, command: list[str], **kwargs: Any) -> None:
        self.labels.append(label)
        if label == "python-software":
            target = self.directory / "python-software"
            target.mkdir()
            (target / "summary.json").write_text(json.dumps(self.report))


def shard_report() -> dict[str, Any]:
    # Same public producer protocol as m3_s7_python_shards.run(), not pytest's
    # per-process protocol. The parent and child counts must both be checked.
    return {
        "status": "complete_Python_software_selection_passed",
        "parent_collected": 12,
        "actual_passed": 12,
        "shards": 4,
        "failed": 0,
        "skipped": 0,
        "unexpected": 0,
        "original_node_ids_preserved": True,
    }


def test_valid_shard_report_still_requires_all_other_engineering_quality_commands(
    tmp_path: Path,
) -> None:
    stack = QualityStack(tmp_path, shard_report())
    actual = entry.quality(cast(SourceStack, stack), {})
    assert actual["actual_passed"] == 12
    assert set(stack.labels) == {
        "frontend-quality",
        "python-format",
        "python-lint",
        "python-typecheck",
        "secrets",
        "licenses",
        "baseline",
        "python-software",
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "started"),
        ("parent_collected", 13),
        ("actual_passed", 0),
        ("skipped", 1),
        ("unexpected", 1),
        ("failed", 1),
    ],
)
def test_partial_or_nonpassing_software_report_cannot_complete_quality(
    tmp_path: Path, field: str, value: Any
) -> None:
    report = shard_report()
    report[field] = value
    with pytest.raises(RuntimeError, match="exact collection"):
        entry.quality(cast(SourceStack, QualityStack(tmp_path, report)), {})
