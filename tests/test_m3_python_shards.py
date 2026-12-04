"""Software routing coverage and original outcomes cannot be replaced by counts."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import m3_s7_python_gate as gate
from scripts import m3_s7_python_shards as shards
from scripts.m3_s7_python_shards import function_selector, partition, validate_shard


def save_execution(directory: Path, nodes: list[str]) -> None:
    directory.mkdir(mode=0o700)
    gate.write_private(directory / "collection.json", {"collected": nodes})
    gate.write_private(
        directory / "python-results.json",
        {
            "schema_version": 1,
            "collected": nodes,
            "test_cases": [{"nodeid": node, "outcome": "passed"} for node in nodes],
            "passed": len(nodes),
            "failed": 0,
            "skipped": 0,
            "unexpected": 0,
            "exit_code": 0,
        },
    )


def test_generated_parameter_id_is_preserved_and_routes_by_whole_function() -> None:
    # A parameter can contain both :: and [, including large negative fixtures.
    node = 'tests/unit.py::TestClass::test_example[payload::["x"]]'
    assert function_selector(node) == "tests/unit.py::TestClass::test_example"
    nodes = [
        f"tests/unit_{number // 5}.py::test_{number}[generated::{case}]"
        for number in range(20)
        for case in range(number + 1)
    ]
    before = list(nodes)
    shards = partition(nodes, 4)
    assigned = [key for shard in shards for key in shard]
    assert len(assigned) == len(set(assigned)) == 20
    assert sum(sum(shard.values()) for shard in shards) == len(nodes)
    assert all(
        len([shard for shard in shards if function_selector(node) in shard]) == 1 for node in nodes
    )
    assert nodes == before
    for number in range(4):
        file = f"tests/unit_{number}.py"
        assert (
            len([shard for shard in shards if any(key.startswith(file + "::") for key in shard)])
            == 1
        )


@pytest.mark.parametrize("count", [0, 5, -1])
def test_invalid_parallelism_fails_before_a_process_can_start(count: int) -> None:
    with pytest.raises(RuntimeError):
        partition(["tests/unit.py::test_case"], count)


@pytest.mark.parametrize("nodes", [[], ["tests/unit.py::test_a"] * 2])
def test_missing_or_duplicate_parent_collection_cannot_be_partitioned(nodes: list[str]) -> None:
    with pytest.raises(RuntimeError):
        partition(nodes, 1)


@pytest.mark.parametrize(
    "node",
    [
        "/private/unit.py::test_a",
        "tests/../unit.py::test_a",
        "tests/unit.py",
        "tests/unit.py::not-a-function",
    ],
)
def test_routing_refuses_non_repository_or_non_function_selectors(node: str) -> None:
    with pytest.raises(RuntimeError):
        function_selector(node)


def test_each_child_validates_its_own_original_parameter_ids(tmp_path: Path) -> None:
    directory = tmp_path / "execution"
    nodes = ["tests/unit.py::test_case[child-original-UUID]"]
    save_execution(directory, nodes)
    actual = validate_shard(directory, {"tests/unit.py::test_case": 1})
    assert actual["collection"] == nodes
    assert actual["summary"]["passed"] == 1


@pytest.mark.parametrize(
    "prefix", ["apps/api/tests", "workers/agent/tests", "packages/py/domain/tests", "tests"]
)
def test_every_registered_software_test_root_routes_without_being_omitted(prefix: str) -> None:
    assert (
        function_selector(prefix + "/test_unit.py::test_example[param::value]")
        == prefix + "/test_unit.py::test_example"
    )


@pytest.mark.parametrize(
    "assigned",
    [{"tests/unit.py::test_case": 2}, {"tests/unit.py::test_substituted": 1}],
)
def test_a_matching_green_count_cannot_hide_different_function_coverage(
    tmp_path: Path, assigned: dict[str, int]
) -> None:
    directory = tmp_path / "execution"
    save_execution(directory, ["tests/unit.py::test_case[original]"])
    with pytest.raises(RuntimeError, match="function assignment"):
        validate_shard(directory, assigned)


@pytest.mark.parametrize("mutation", ["changed_identity", "skipped", "reordered", "missing_case"])
def test_child_original_report_cannot_be_normalized_or_partially_accepted(
    tmp_path: Path, mutation: str
) -> None:
    directory = tmp_path / "execution"
    nodes = ["tests/unit.py::test_case[one]", "tests/unit.py::test_case[two]"]
    save_execution(directory, nodes)
    path = directory / "python-results.json"
    report = json.loads(path.read_text())
    if mutation == "changed_identity":
        report["collected"][0] = "tests/unit.py::test_case[replacement]"
    elif mutation == "skipped":
        report["test_cases"][0]["outcome"] = "skipped"
    elif mutation == "reordered":
        report["test_cases"].reverse()
    else:
        report["test_cases"].pop()
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError):
        validate_shard(directory, {"tests/unit.py::test_case": 2})


def test_a_failed_child_retains_all_process_receipts_without_a_green_aggregate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Explicit process-orchestration doubles; not a real full-software result.
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.delenv("PYTEST_PLUGINS", raising=False)
    monkeypatch.setattr(shards, "ROOT", tmp_path)
    monkeypatch.setattr(shards, "source_fingerprint", lambda _: "a" * 64)

    def collect(_: Any, *, plugins: Any) -> int:
        plugins[0].nodes = ["tests/a.py::test_one", "tests/b.py::test_two"]
        gate.write_private(plugins[0].output, {"collected": plugins[0].nodes})
        return 0

    def fail(command: Any, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        kwargs["stdout"].write(b"explicit failed software process fixture\n")
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(pytest, "main", collect)
    monkeypatch.setattr(subprocess, "run", fail)
    output = tmp_path / "output"
    with pytest.raises(RuntimeError, match="all original reports retained"):
        shards.run(output, 2)
    assert not (output / "summary.json").exists()
    assert len(json.loads((output / "process-results.json").read_text())["outcomes"]) == 2
    assert all((output / f"shard-{number}/process.json").is_file() for number in (1, 2))
