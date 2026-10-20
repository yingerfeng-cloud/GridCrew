"""Offline schema compatibility and strict commands; PostgreSQL execution remains paused."""

import ast
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from gridcrew_contracts.employee_activations import (
    ChangeEmployeeWorkspaceActivations,
    DisableEmployeeRequest,
)
from gridcrew_persistence.assembly_models import EmployeeActivationEvent, EmployeeReleaseRevocation
from sqlalchemy import Table


def source() -> dict[str, Any]:
    tree = ast.parse(Path("migrations/versions/0048_m3_workspace_activation.py").read_text())
    return {
        t.id: ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign)
        for t in n.targets
        if isinstance(t, ast.Name)
    }


def test_configuration_extends_one_linear_migration_without_a_parallel_execution_table() -> None:
    m = source()
    chain = ScriptDirectory.from_config(Config("migrations/alembic.ini"))
    assert len(chain.get_heads()) == 1
    assert m["revision"] in {r.revision for r in chain.walk_revisions()}
    assert m["down_revision"] == "0047_m3_employee_publication"
    assert "CREATE TABLE" not in m["DDL"]
    assert (
        "activation_transition" in m["DDL"]
        and "employee workspace configuration exceeds" in m["DDL"]
    )


def test_history_and_actor_composite_links_match_the_existing_scoped_tables() -> None:
    table = cast(Table, EmployeeActivationEvent.__table__)
    link = next(c for c in table.foreign_key_constraints if c.name == "fk_activation_event_mapping")
    assert link.column_keys == ["tenant_id", "employee_id", "workspace_id"]
    assert link.deferrable and link.initially == "DEFERRED"
    actor = next(
        c for c in table.foreign_key_constraints if c.name == "fk_activation_event_actor_scope"
    )
    assert actor.column_keys == ["tenant_id", "actor_id"]
    revocation = cast(Table, EmployeeReleaseRevocation.__table__)
    assert any(
        c.name == "fk_release_revocation_actor_scope" for c in revocation.foreign_key_constraints
    )
    assert "REFERENCES tenant_memberships(tenant_id,principal_id)" in source()["DDL"]


def test_configuration_and_revocation_require_atomic_original_history_and_safe_downgrade() -> None:
    m = source()
    assert "CREATE CONSTRAINT TRIGGER activation_atomic_receipt" in m["DDL"]
    assert "CREATE CONSTRAINT TRIGGER assembly_revocation_source" in m["DDL"]
    assert "DEFERRABLE INITIALLY DEFERRED" in m["DDL"]
    assert "a.after_summary=b.payload->'result'" in m["DDL"]
    assert "activation cannot restore disabled identity or removed membership" in m["DDL"]
    assert "employee configuration history exists; use a forward repair" in m["DOWNGRADE_DDL"]
    assert "REVOKE DELETE ON employee_workspace_activations" in m["DDL"]


@pytest.mark.parametrize(
    "bad",
    [
        "coerced_flag",
        "nil_space",
        "bool_revision",
        "missing_previous",
        "duplicate_spaces",
        "client_passed",
    ],
)
def test_activation_commands_reject_ambiguous_or_client_asserted_inputs(bad: str) -> None:
    row = {"workspace_id": str(UUID(int=1)), "expected_revision": 0, "expected_release_id": None}
    body: dict[str, Any] = {
        "release_id": str(UUID(int=2)),
        "candidate_checksum": "a" * 64,
        "dependency_checksum": "b" * 64,
        "targets": [row],
        "reason": "合成结构校验",
    }
    if bad == "coerced_flag":
        body["make_default"] = "true"
    elif bad == "nil_space":
        row["workspace_id"] = str(UUID(int=0))
    elif bad == "bool_revision":
        row["expected_revision"] = True
    elif bad == "missing_previous":
        row["expected_revision"] = 1
    elif bad == "duplicate_spaces":
        body["targets"] = [row, row]
    else:
        body["passed"] = True
    with pytest.raises(ValueError):
        ChangeEmployeeWorkspaceActivations.model_validate(body)


@pytest.mark.parametrize(
    "body",
    [
        {"reason": "合成", "stop_employee": False},
        {"reason": "合成", "stop_employee": "false"},
        {
            "reason": "合成",
            "stop_employee": True,
            "targets": [
                {
                    "workspace_id": str(UUID(int=1)),
                    "expected_revision": 1,
                    "expected_release_id": str(UUID(int=2)),
                }
            ],
        },
    ],
)
def test_global_and_selected_space_stop_scopes_cannot_be_confused(body: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        DisableEmployeeRequest.model_validate(body)
