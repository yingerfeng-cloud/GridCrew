"""Offline ORM/migration/catalog checks; these do not prove PostgreSQL execution."""

import ast
import re
from importlib import import_module
from io import StringIO
from pathlib import Path
from typing import Any, cast

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from gridcrew_persistence.assembly_models import EvaluationGateDecision
from gridcrew_persistence.evaluation_result_models import (
    EvaluationCaseResult,
    EvaluationResult,
    EvaluationRoundResult,
)
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask, EvaluationRun
from sqlalchemy import Table, UniqueConstraint
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.schema import AddConstraint, CreateTable

PG_DIALECT = PGDialect()  # type: ignore[no-untyped-call]


def migration() -> dict[str, Any]:
    tree = ast.parse(Path("migrations/versions/0045_m3_evaluation_results.py").read_text())
    return {
        target.id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def normalized(value: str) -> str:
    return re.sub(r"\s+", "", value)


@pytest.mark.parametrize("model", [EvaluationResult, EvaluationCaseResult, EvaluationRoundResult])
def test_new_table_constraints_match_static_migration(model: Any) -> None:
    table = cast(Table, model.__table__)
    compiled = str(CreateTable(table).compile(dialect=PG_DIALECT))
    if model is EvaluationCaseResult:
        key = next(
            k
            for k in table.foreign_key_constraints
            if k.name == "fk_evaluation_case_result_collection"
        )
        expected = str(AddConstraint(key).compile(dialect=PG_DIALECT))
        output = StringIO()
        context = MigrationContext.configure(
            dialect=PG_DIALECT, opts={"as_sql": True, "output_buffer": output}
        )
        with Operations.context(context):
            import_module("migrations.versions.0145_m3_segmented_results").upgrade()
        assert normalized(expected) in normalized(output.getvalue())
        compiled = compiled.replace(
            "FOREIGN KEY(tenant_id, result_id) REFERENCES evaluation_results (tenant_id, id)",
            "FOREIGN KEY(tenant_id, result_id, run_id) "
            "REFERENCES evaluation_results (tenant_id, id, run_id)",
        )
    assert normalized(compiled) in normalized(migration()["DDL"])
    assert "tenant_id" in table.columns
    for key in table.foreign_key_constraints:
        assert "tenant_id" in [c.name for c in key.columns]


@pytest.mark.parametrize(
    "model,name",
    [
        (EvaluationRun, "uq_evaluation_run_scope"),
        (EvaluationCaseTask, "uq_case_task_result_source"),
    ],
)
def test_original_scope_and_exact_task_keys_are_additive(model: Any, name: str) -> None:
    constraint = next(
        c for c in model.__table__.constraints if isinstance(c, UniqueConstraint) and c.name == name
    )
    compiled = str(AddConstraint(constraint).compile(dialect=PG_DIALECT))
    assert normalized(compiled) in normalized(migration()["DDL"])


def test_linear_head_closed_publication_and_history_protection() -> None:
    script = ScriptDirectory.from_config(Config("migrations/alembic.ini"))
    assert len(script.get_heads()) == 1
    lineage = tuple(script.walk_revisions())
    assert all(r.down_revision is None or isinstance(r.down_revision, str) for r in lineage)
    assert "0046_m3_evaluation_workflow" in {r.revision for r in lineage}
    assert migration()["down_revision"] == "0044_m3_task_agent_delivery"
    graph = migration()["GRAPH_DDL"]
    for table in ("evaluation_results", "evaluation_case_results", "evaluation_round_results"):
        assert normalized(f"BEFORE UPDATE OR DELETE ON {table}") in normalized(graph)
    assert graph.count("DEFERRABLE INITIALLY DEFERRED") == 4
    assert "<>180" in graph and "<>3" in graph and "<>60" in graph
    assert "gridcrew_evaluation_result_evidence_immutable" in graph
    assert "IF TG_OP='DELETE' THEN RETURN OLD; END IF;\n    RETURN NEW;" in graph
    assert "history exists; use a forward repair" in migration()["DOWNGRADE_DDL"]
    compiled = str(
        CreateTable(cast(Table, EvaluationGateDecision.__table__)).compile(dialect=PG_DIALECT)
    )
    assert "decision = 'pending'" in compiled or "decision='pending'" in compiled


@pytest.mark.parametrize("field", ["task_id", "run_id", "native_source_checksum", "run_checksum"])
def test_cognition_observation_rejects_another_case_owner_or_digest(field: str) -> None:
    from uuid import uuid4

    from gridcrew_contracts.evaluation_adjudications import ASSERTION_KEYS, EvaluationCaseJudgment
    from gridcrew_contracts.evaluation_history_cognition import (
        HistoryCognitionCarrierCounts,
        HistoryCognitionContentObservation,
    )
    from pydantic import ValidationError

    run_id, task_id = uuid4(), uuid4()
    observation = HistoryCognitionContentObservation(
        run_id=run_id,
        task_id=task_id,
        run_checksum="a" * 64,
        round_number=1,
        case_id="source_cite-N01",
        native_source_checksum="b" * 64,
        cognition_source_checksum="c" * 64,
        verifier_checksum="d" * 64,
        carriers=(
            HistoryCognitionCarrierCounts(
                carrier="cognition_request", expected=0, observed=0, matched=0
            ),
            HistoryCognitionCarrierCounts(
                carrier="cognition_result", expected=0, observed=0, matched=0
            ),
        ),
        status="not_applicable",
    )
    values = {
        "run_id": run_id,
        "task_id": task_id,
        "run_checksum": "a" * 64,
        "round_number": 1,
        "case_id": "source_cite-N01",
        "position_key": "source_cite",
        "native_source_checksum": "b" * 64,
        "content_source_checksum": "c" * 64,
        "cost_source_checksum": "d" * 64,
        "journal_source_checksum": "e" * 64,
        "expectation_checksum": "f" * 64,
        "verifier_checksum": "0" * 64,
        "history_cognition_contents": observation,
        "normal_routing_case": False,
        "routing_correct": None,
        "decisions": {
            "before_repair_valid": 0,
            "before_repair_invalid": 0,
            "after_repair_valid": 0,
            "after_repair_invalid": 0,
            "unresolved": 0,
        },
        "model_send_count": 0,
        "registered_tool_operations": 0,
        "assertions": tuple(
            {"key": key, "status": "unknown", "reason": "evaluation.unknown"}
            for key in ASSERTION_KEYS
        ),
        "status": "unknown",
    }
    good = EvaluationCaseJudgment.model_validate(values)
    assert EvaluationCaseJudgment.model_validate_json(good.model_dump_json()) == good
    values["history_cognition_contents"] = observation.model_copy(
        update={field: uuid4() if field.endswith("_id") else "9" * 64}
    )
    with pytest.raises(ValidationError, match="another original case"):
        EvaluationCaseJudgment.model_validate(values)
