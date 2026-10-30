"""0089 is offline-checked only; SQL emission is not actual PostgreSQL validation."""

import hashlib
import io
import json
from importlib import import_module
from pathlib import Path
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_request_inputs import (
    bind_case_request,
    compile_case_request_input,
    request_manifest_checksum,
    synthetic_request_manifest,
)
from gridcrew_contracts.evaluation_requests import EvaluationRequestBinding

from scripts.m3_database_support import migration_head

MIGRATION = import_module("migrations.versions.0089_m3_business_request_manifest")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
ROOT = Path(__file__).resolve().parents[1]


def test_real_migration_head_fits_existing_alembic_version_column(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert MIGRATION.revision == "0089_m3_request_manifest_v2"
    assert len(MIGRATION.revision) <= 32
    assert len(migration_head(ROOT)) <= 32
    # The original 33-character revision passed offline SQL generation but fails
    # the actual application gate before any database operation is permitted.
    monkeypatch.setattr(
        "scripts.m3_database_support.ScriptDirectory.get_heads",
        lambda _self: ["0089_m3_business_request_manifest"],
    )
    with pytest.raises(ValueError, match="existing Alembic version_num length"):
        migration_head(ROOT)


def test_new_manifest_and_sixty_sql_input_hashes_are_the_exact_compiled_version() -> None:
    assert MIGRATION.down_revision == "0088_m3_file_v3_result_graph"
    manifest = synthetic_request_manifest(version=2)
    assert json.loads(MIGRATION.MANIFEST_V2_JSON) == manifest.model_dump(mode="json")
    # This prior immutable source version remains admitted after later migrations.
    assert MIGRATION.NEW_CODE == "9554b365ed9ee73b273738b08832ecaeac7c19657e411d71735939441c9a359e"
    result = {}
    for case in evaluation_preset().cases:
        binding = EvaluationRequestBinding(
            dataset_id=UUID(int=1),
            dataset_version=2,
            dataset_checksum="a" * 64,
            request_manifest_checksum=request_manifest_checksum(manifest),
            case_id=case.case_id,
        )
        raw = compile_case_request_input(case, bind_case_request(manifest, binding))
        result[case.case_id] = {"checksum": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}
    assert result == MIGRATION.FROZEN_INPUTS_V2


@pytest.mark.parametrize("down", [False, True])
def test_three_exact_guard_replacements_preserve_installed_objects(
    monkeypatch: pytest.MonkeyPatch,
    down: bool,
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    (MIGRATION.downgrade if down else MIGRATION.upgrade)()
    if down:
        assert statements.pop(0) == MIGRATION.DOWNGRADE_GUARD
    assert len(statements) == 3
    assert all("original IS DISTINCT FROM $before$" in statement for statement in statements)
    assert all(
        token not in statement.upper()
        for statement in statements
        for token in (
            "DROP FUNCTION",
            "ALTER TABLE",
            "DISABLE TRIGGER",
            "GRANT ",
            "REVOKE ",
        )
    )
    for name in MIGRATION.FUNCTIONS:
        before, after = MIGRATION.original_body(name), MIGRATION.updated_body(name)
        assert len(after) > len(before)
        assert "RETURN NEW" in before and "RETURN NEW" in after
        # Existing exact hashes, source/policy/scoped conditions remain in place.
        assert MIGRATION.INPUTS.MANIFEST_JSON in after if name != MIGRATION.FUNCTIONS[2] else True
        assert MIGRATION.MANIFEST_V2_JSON in after


def test_partial_freeze_fails_before_emitting_any_statement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    monkeypatch.setattr(MIGRATION, "FROZEN_INPUTS_V2", {})
    with pytest.raises(ValueError, match="freeze differs"):
        MIGRATION.upgrade()
    assert statements == []


@pytest.mark.parametrize("down", [False, True])
def test_offline_alembic_chain_uses_0088_overlay_without_database(
    monkeypatch: pytest.MonkeyPatch,
    down: bool,
) -> None:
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
    assert MIGRATION.revision in sql
    assert "0089_m3_business_request_manifest" not in sql
    assert sql.count("DO $migration$") == 3
    assert all(token not in sql.upper() for token in ("CREATE TABLE", "DROP TABLE", "DELETE FROM"))
    assert "business request Suite needs exact manifest and verifier" in sql
    if down:
        assert sql.index("business request history prevents downgrade") < sql.index(
            "DO $migration$"
        )
