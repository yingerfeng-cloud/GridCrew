from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import yaml  # type: ignore[import-untyped]

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/m0-gates.yml"
REQUIRED_JOBS = {
    "baseline-docs",
    "frontend",
    "python",
    "architecture",
    "contracts",
    "integration-smoke",
    "security-and-license",
}


def workflow_document() -> dict[str, Any]:
    return cast(dict[str, Any], yaml.safe_load(WORKFLOW.read_text(encoding="utf-8")))


def test_m0_workflow_has_all_required_independent_gates() -> None:
    jobs = workflow_document()["jobs"]
    assert REQUIRED_JOBS == set(jobs)


def test_actions_are_versioned_and_permissions_are_read_only() -> None:
    workflow = workflow_document()
    assert workflow["permissions"] == {"contents": "read"}
    for job in workflow["jobs"].values():
        for step in job["steps"]:
            action = step.get("uses")
            if not action:
                continue
            assert "@" in action
            assert not action.endswith(("@main", "@master", "@latest"))


def test_integration_stack_always_has_a_cleanup_step() -> None:
    steps = workflow_document()["jobs"]["integration-smoke"]["steps"]
    cleanup = next(step for step in steps if step.get("name") == "Stop integration stack")
    assert cleanup["if"] == "always()"


def test_integration_gate_runs_the_non_skippable_m1_verifier() -> None:
    steps = workflow_document()["jobs"]["integration-smoke"]["steps"]
    commands = "\n".join(str(step.get("run", "")) for step in steps)

    assert "generate_m1_verification_env.py" in commands
    assert "playwright install --with-deps chromium" in commands
    assert "python scripts/gridcrew.py verify-m1" in commands
