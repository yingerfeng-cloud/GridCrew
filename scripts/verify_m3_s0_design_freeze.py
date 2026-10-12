"""Verify the approved S0 design sources, without reading private credentials."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path("docs/tasks/evidence/m3_s0_design_freeze_20261012.json")
APPROVED_PATHS = frozenset(
    {
        "docs/tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md",
        "docs/tasks/GridCrew_M3_阶段拆分与验收标准.md",
        "docs/tasks/GridCrew_M3_S0_设计冻结与运行门禁澄清提案.md",
        *[
            "docs/architecture/" + name
            for name in (
                "M3_ARCHITECTURE_DESIGN.md",
                "M3_DATA_MODEL.md",
                "M3_API_PERMISSION_MATRIX.md",
                "M3_RUNTIME_CONTRACTS.md",
                "M3_MODEL_POLICY_PLAN.md",
                "M3_MODEL_PRICE_REFERENCE.json",
                "M3_EVALUATION_DESIGN.md",
                "M3_EVALUATION_CASE_PLAN.json",
                "M3_TECH_STACK_BASELINE.md",
            )
        ],
        "tests/fixtures/m3_parallel/synthetic_dataset.json",
        "tests/fixtures/m3_parallel/candidate_expectations.json",
        "packages/py/application/src/gridcrew_application/evaluation.py",
        "packages/py/application/src/gridcrew_application/evaluation_preparation.py",
        "packages/py/contracts/src/gridcrew_contracts/evaluation.py",
        ".env.m3.example",
        "uv.lock",
        "pnpm-lock.yaml",
    }
)


def verify(root: Path) -> list[str]:
    document = json.loads((root / MANIFEST).read_text())
    errors = []
    if document.get("status") != "design_frozen_runtime_not_verified":
        errors.append("freeze status must retain the runtime verification boundary")
    config = document["safe_configuration"]
    if (
        config["calls_enabled"]
        or config["live_model_verified"]
        or config["runtime_budget_ledger_verified"]
    ):
        errors.append("S0 cannot assert runtime model/ledger gates passed")
    if config["currency"] != "CNY" or config["budgets"] != {
        "total": "500",
        "daily": "100",
        "round": "30",
        "task": "1",
    }:
        errors.append("authorized currency or budget differs from frozen approval")
    paths = [entry["path"] for entry in document["files"]]
    if len(paths) != 20 or set(paths) != APPROVED_PATHS:
        errors.append("freeze must contain the 20 distinct approved source files")
    for entry in document["files"]:
        path = Path(entry["path"])
        if entry["path"] not in APPROVED_PATHS:
            errors.append("freeze contains an unsafe/private file reference")
            continue
        source = root / path
        if source.is_symlink() or not source.is_file() or source.resolve() != root.resolve() / path:
            errors.append(f"frozen source absent or redirected: {path}")
            continue
        content = source.read_bytes()
        if len(content) != entry["bytes"] or hashlib.sha256(content).hexdigest() != entry["sha256"]:
            errors.append(f"frozen source changed: {path}")
    return errors


def main() -> int:
    errors = verify(ROOT)
    if errors:
        print("M3 S0 design freeze: FAILED")
        for error in errors:
            print("- " + error)
        return 1
    print("M3 S0 design freeze: PASSED (20 sources; runtime gates remain unverified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
