"""Run the complete Python software selection in disjoint, verified process shards.

Every child independently collects then executes in one process. Parent collection
routes whole test functions, so generated parameter IDs are never normalized or
borrowed across processes. This is a software gate, never complete M3 acceptance.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import m3_s7_python_gate as gate
from scripts.m3_database_support import ROOT, controlled_environment, source_fingerprint
from scripts.m3_software_results import _read_private_report, verify_pytest_result


def read(path: Path) -> dict[str, Any]:
    value = json.loads(_read_private_report(path))
    if not isinstance(value, dict):
        raise RuntimeError("software receipt is not an object")
    return value


def function_selector(node: str) -> str:
    unparameterized = node.split("[", 1)[0]
    path, sep, function = unparameterized.rpartition("::")
    file = path.split("::", 1)[0]
    if (
        not sep
        or Path(file).is_absolute()
        or ".." in Path(file).parts
        or not file.endswith(".py")
        or "\\" in file
        or "\x00" in file
    ):
        raise RuntimeError("software routing requires a repository test function")
    name = function.split("[", 1)[0]
    if not name.isidentifier():
        raise RuntimeError("non-function test needs explicit software routing")
    # Used only to route complete functions. Original node IDs remain unchanged.
    return path + "::" + name


def partition(nodes: list[str], count: int) -> list[dict[str, int]]:
    if not 1 <= count <= 4 or not nodes or len(nodes) != len(set(nodes)):
        raise RuntimeError("distinct nonempty collection and one to four shards required")
    routes = Counter(function_selector(node) for node in nodes)
    files: dict[str, dict[str, int]] = {}
    for selector, size in routes.items():
        files.setdefault(selector.split("::", 1)[0], {})[selector] = size
    if len(files) < count:
        raise RuntimeError("each software shard must be nonempty")
    result: list[dict[str, int]] = [{} for _ in range(count)]
    weights = [0] * count
    # Keep every module's fixture lifecycle and test ordering in one process.
    for _, functions in sorted(files.items(), key=lambda row: (-sum(row[1].values()), row[0])):
        target = min(range(count), key=lambda index: (weights[index], index))
        result[target].update(functions)
        weights[target] += sum(functions.values())
    if Counter({key: size for row in result for key, size in row.items()}) != routes:
        raise RuntimeError("software shard plan lost or duplicated a test function")
    return result


def validate_shard(directory: Path, selectors: dict[str, int]) -> dict[str, Any]:
    original = read(directory / "collection.json")["collected"]
    summary = verify_pytest_result(directory / "python-results.json", original)
    actual = Counter(function_selector(node) for node in original)
    if dict(actual) != selectors:
        raise RuntimeError("child collection differs from its complete function assignment")
    return {"collection": original, "summary": summary, "selectors": selectors}


def child(plan_path: Path) -> None:
    plan = read(plan_path)
    if plan["source_sha256"] != source_fingerprint(ROOT):
        raise RuntimeError("child software source changed before execution")
    selectors = plan["selectors"]
    if (
        not isinstance(selectors, dict)
        or not selectors
        or any(
            function_selector(k) != k or type(v) is not int or v < 1 for k, v in selectors.items()
        )
    ):
        raise RuntimeError("child needs exact complete function assignments")
    directory = plan_path.parent / "execution"
    directory.mkdir(mode=0o700)
    gate.SELECTION = (*gate.SELECTION, *sorted(selectors))
    gate.run(directory)
    value = validate_shard(directory, selectors)
    if source_fingerprint(ROOT) != plan["source_sha256"]:
        raise RuntimeError("software source changed during child execution")
    gate.write_private(
        plan_path.parent / "verified.json",
        {
            "status": "complete_assigned_functions_passed",
            "source_sha256": plan["source_sha256"],
            "passed": value["summary"]["passed"],
            "function_count": len(selectors),
            "original_node_ids_preserved": True,
            "not_full_M3": True,
        },
    )


def run(directory: Path, count: int) -> dict[str, Any]:
    import pytest

    if os.environ.get("PYTEST_ADDOPTS") or os.environ.get("PYTEST_PLUGINS"):
        raise RuntimeError("software routing refuses inherited selection overrides")
    if not 1 <= count <= 4:
        raise RuntimeError("software execution requires one to four shards")
    if (
        directory.exists()
        or any(p.is_symlink() for p in (directory, *directory.parents))
        or not directory.parent.is_dir()
    ):
        raise RuntimeError("software routing requires a new private output directory")
    directory.mkdir(mode=0o700)
    source = source_fingerprint(ROOT)
    collector = gate.Collection(directory / "parent-collection.json")
    if (
        pytest.main(
            [*gate.SELECTION, "-q", "-p", "pytest_asyncio.plugin", "--collect-only"],
            plugins=[collector],
        )
        != 0
    ):
        raise RuntimeError("parent independent software collection failed")
    shards = partition(collector.nodes, count)
    gate.write_private(
        directory / "routing.json",
        {
            "source_sha256": source,
            "collected_count": len(collector.nodes),
            "functions": dict(Counter(function_selector(node) for node in collector.nodes)),
            "shards": shards,
            "same_parameter_ids_across_processes_claimed": False,
        },
    )
    environment = controlled_environment(os.environ)
    environment.update(
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        GRIDCREW_ENV_FILE=str(directory / "no-provider-env"),
        PYTHONPATH=str(ROOT),
    )
    for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        environment.pop(key, None)
    plans: list[Path] = []
    for index, selectors in enumerate(shards):
        folder = directory / ("shard-" + str(index + 1))
        folder.mkdir(mode=0o700)
        plan = folder / "plan.json"
        gate.write_private(plan, {"source_sha256": source, "selectors": selectors})
        plans.append(plan)

    def execute(plan: Path) -> dict[str, Any]:
        path = plan.parent / "original.log"
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        started = time.monotonic()
        error_type = None
        exit_code = None
        try:
            with os.fdopen(descriptor, "wb") as log:
                process = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "--child", str(plan)],
                    cwd=ROOT,
                    env=environment,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=10800,
                    check=False,
                )
                exit_code = process.returncode
        except Exception as error:
            error_type = type(error).__name__
        receipt = {
            "exit_code": exit_code,
            "error_type": error_type,
            "seconds": time.monotonic() - started,
            "log_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        gate.write_private(plan.parent / "process.json", receipt)
        return receipt

    # Finite independent software processes, no model requests or service mutation.
    with ThreadPoolExecutor(max_workers=count) as pool:
        outcomes = list(pool.map(execute, plans))
    gate.write_private(directory / "process-results.json", {"outcomes": outcomes})
    if any(row["exit_code"] != 0 or row["error_type"] for row in outcomes):
        raise RuntimeError("one or more software shards failed; all original reports retained")
    verified = [
        validate_shard(plan.parent / "execution", row)
        for plan, row in zip(plans, shards, strict=True)
    ]
    actual = [node for item in verified for node in item["collection"]]
    if (
        len(actual) != len(collector.nodes)
        or len(actual) != len(set(actual))
        or source_fingerprint(ROOT) != source
    ):
        raise RuntimeError("software aggregate has duplicate, missing cases or changed source")
    summary = {
        "status": "complete_Python_software_selection_passed",
        "source_sha256": source,
        "parent_collected": len(collector.nodes),
        "actual_passed": len(actual),
        "shards": count,
        "failed": 0,
        "skipped": 0,
        "unexpected": 0,
        "actual_child_node_ids": actual,
        "original_node_ids_preserved": True,
        "parameter_ids_across_processes_normalized": False,
        "full_M3_acceptance": False,
    }
    gate.write_private(directory / "summary.json", summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--shards", type=int, default=4)
    parser.add_argument("--child", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.chdir(ROOT)
    if bool(args.output) == bool(args.child):
        parser.error("exactly one output or internal child plan is required")
    if os.environ.get("PYTEST_ADDOPTS") or os.environ.get("PYTEST_PLUGINS"):
        parser.error("software routing refuses inherited selection overrides")
    safe = controlled_environment(os.environ)
    os.environ.clear()
    os.environ.update(safe, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    selected = args.output if args.output else args.child.parent
    os.environ["GRIDCREW_ENV_FILE"] = str(selected / "no-provider-env")
    try:
        if args.child:
            child(args.child)
        else:
            value = run(args.output, args.shards)
            print(json.dumps({k: v for k, v in value.items() if k != "actual_child_node_ids"}))
    except Exception as error:
        print(
            f"Software shard gate failed ({type(error).__name__}); original receipts retained",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
