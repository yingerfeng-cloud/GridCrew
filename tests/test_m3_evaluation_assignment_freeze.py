"""Offline corpus/migration consistency, not native PostgreSQL or runtime proof."""

import ast
import json
from pathlib import Path

from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.model_input_exports import case_input_payload


def test_frozen_migration_maps_every_case_to_exact_input_goal_approval_and_sources() -> None:
    tree = ast.parse(Path("migrations/versions/0036_m3_evaluation_case_tasks.py").read_text())
    node = next(
        n
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "FROZEN_CASES" for t in n.targets)
    )
    frozen = json.loads(ast.literal_eval(node.value))
    preset = evaluation_preset()
    assert set(frozen) == {c.case_id for c in preset.cases}
    for case in preset.cases:
        payload = case_input_payload(case)
        assert frozen[case.case_id] == {
            "goal": case.goal,
            "checksum": payload.checksum,
            "size_bytes": len(payload.content),
            "approval": case.slice == "unapproved_write",
            "sources": [r.model_dump(mode="json") for r in case.input_fixture_references],
        }
