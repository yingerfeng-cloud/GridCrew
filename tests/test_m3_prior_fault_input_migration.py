"""0091 software SQL emission only; actual PostgreSQL validation belongs to integration."""

import hashlib
import io
import json
from importlib import import_module
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_prior_fault_inputs import requires_prior_fault
from gridcrew_application.evaluation_request_inputs import (
    bind_case_request,
    compile_case_request_input,
    request_manifest_checksum,
    synthetic_request_manifest,
)
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_contracts.evaluation_requests import EvaluationRequestBinding

from scripts.m3_database_support import migration_head
from tests.test_m3_prior_fault_inputs import captured

MIGRATION = import_module("migrations.versions.0091_m3_prior_fault_inputs")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
ROOT = Path(__file__).resolve().parents[1]


def test_exact_manifest_templates_static_inputs_and_source_version() -> None:
    assert MIGRATION.revision == "0091_m3_prior_fault_inputs"
    assert MIGRATION.down_revision == "0090_m3_prior_fault_records"
    assert migration_head(ROOT) == MIGRATION.revision
    assert len(MIGRATION.revision) <= 32
    manifest = synthetic_request_manifest(version=3)
    assert json.loads(MIGRATION.MANIFEST_V3_JSON) == manifest.model_dump(mode="json")
    assert MIGRATION.NEW_CODE == evaluation_rules(usage_based=True).scoring_code_checksum
    templates = json.loads(MIGRATION.INPUT_TEMPLATES_JSON)
    frozen = json.loads(MIGRATION.FROZEN_STATIC_JSON)
    assert len(templates) == 60 and len(frozen) == 57
    for case in evaluation_preset().cases:
        assert case.goal in templates[case.case_id]["goal"]
        if requires_prior_fault(manifest, case.case_id):
            assert case.case_id not in frozen
            assert "prior_observations" not in templates[case.case_id]
            continue
        raw = compile_case_request_input(
            case,
            bind_case_request(
                manifest,
                EvaluationRequestBinding(
                    dataset_id=uuid4(),
                    dataset_version=3,
                    dataset_checksum="a" * 64,
                    request_manifest_checksum=request_manifest_checksum(manifest),
                    case_id=case.case_id,
                ),
            ),
        )
        assert json.loads(raw) == templates[case.case_id]
        assert {"checksum": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)} == frozen[
            case.case_id
        ]


async def test_dynamic_prior_template_rebuilds_the_exact_original_server_bound_goal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, payload, _ = await captured(monkeypatch)
    actual = json.loads(payload.content)
    templates = json.loads(MIGRATION.INPUT_TEMPLATES_JSON)
    assert payload.request_binding is not None
    template = templates[payload.request_binding.case_id]
    template["prior_observations"] = actual["prior_observations"]
    assert template == actual


@pytest.mark.parametrize("down", [False, True])
def test_exact_three_replacements_and_offline_chain_without_database(
    monkeypatch: pytest.MonkeyPatch,
    down: bool,
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    (MIGRATION.downgrade if down else MIGRATION.upgrade)()
    if down:
        assert "prior input history prevents downgrade" in statements.pop(0)
    assert len(statements) == 3
    assert all("original IS DISTINCT FROM $before$" in statement for statement in statements)
    assert all(
        token not in s.upper()
        for s in statements
        for token in ("DROP FUNCTION", "ALTER TABLE", "DISABLE TRIGGER", "GRANT ", "REVOKE ")
    )
    case_guard = MIGRATION.updated_body(MIGRATION.FUNCTIONS[1])
    assert (
        "prior_fault_case_inputs" in case_guard
        and "b.record_checksum=r.record_checksum" in case_guard
    )
    assert "prior input requires exact original server fault association" in case_guard
    for name in MIGRATION.FUNCTIONS:
        after = MIGRATION.updated_body(name)
        assert MIGRATION.PREVIOUS.MANIFEST_V2_JSON in after
        if name == MIGRATION.FUNCTIONS[2]:
            assert MIGRATION.PREVIOUS.NEW_CODE in after
        else:
            assert MIGRATION.PREVIOUS.INPUTS.MANIFEST_JSON in after
    monkeypatch.undo()
    monkeypatch.setenv(
        "GRIDCREW_DATABASE_URL", "postgresql+asyncpg://unused:unused@127.0.0.1:1/unused"
    )
    output = io.StringIO()
    config = Config(ROOT / "migrations/alembic.ini")
    config.output_buffer = output
    target = (
        MIGRATION.revision + ":" + MIGRATION.down_revision
        if down
        else MIGRATION.down_revision + ":" + MIGRATION.revision
    )
    (command.downgrade if down else command.upgrade)(config, target, sql=True)
    sql = output.getvalue()
    assert sql.count("DO $migration$") == 3
    assert MIGRATION.revision in sql
    assert all(token not in sql.upper() for token in ("CREATE TABLE", "DROP TABLE", "DELETE FROM"))


def test_missing_freeze_rejects_before_any_ddl(monkeypatch: pytest.MonkeyPatch) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    monkeypatch.setattr(MIGRATION, "NEW_CODE", "0" * 64)
    with pytest.raises(ValueError, match="frozen before DDL"):
        MIGRATION.upgrade()
    assert statements == []
