"""Frozen V3 platform profiles extend the exact installed V1/V2 validator offline."""

import io
import json
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application.position_blueprints import platform_position_templates, template_blueprint

MIGRATION = import_module("migrations.versions.0073_m3_file_structure_roles")
PREVIOUS = import_module("migrations.versions.0070_m3_role_catalog_v2")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
ROOT = Path(__file__).resolve().parents[1]


def test_frozen_profiles_match_compiled_v3_and_keep_every_prior_profile_byte() -> None:
    assert MIGRATION.down_revision == "0072_m3_observer_source_suite"
    assert MIGRATION.FUNCTION == PREVIOUS.FUNCTION_TEMPLATE
    assert json.loads(MIGRATION.V3_PROFILES_JSON) == {
        source.key: {
            "name": source.name,
            "items": list(source.responsibilities),
            "blueprint": template_blueprint(source).model_dump(mode="json"),
        }
        for source in platform_position_templates(version=3)
    }
    old, new = MIGRATION.original_body(), MIGRATION.updated_body()
    assert old == PREVIOUS.updated_template_body()
    added = "    profiles_v3 jsonb := $profilesv3$" + MIGRATION.V3_PROFILES_JSON
    added += "$profilesv3$::jsonb;\n"
    assert new.replace(added, "").replace(MIGRATION.NEW_SELECTION, MIGRATION.OLD_SELECTION) == old
    for version in (1, 2, 3):
        assert all(
            source.checksum in new for source in platform_position_templates(version=version)
        )
    assert PREVIOUS.V2_PROFILES_JSON in new
    assert MIGRATION.__file__ is not None
    assert "gridcrew_application" not in Path(MIGRATION.__file__).read_text()


@pytest.mark.parametrize("downgrade", [False, True])
def test_only_complete_installed_template_function_is_replaced(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    if downgrade:
        MIGRATION.downgrade()
        assert statements.pop(0) == MIGRATION.DOWNGRADE_GUARD
    else:
        MIGRATION.upgrade()
    old, new = MIGRATION.original_body(), MIGRATION.updated_body()
    before, after = (new, old) if downgrade else (old, new)
    assert statements == [HELPER.replacement_sql(MIGRATION.FUNCTION, before, after)]
    assert "original IS DISTINCT FROM $before$" in statements[0]
    assert "pg_get_functiondef(p.oid),p.prosrc" in statements[0]
    assert all(
        term not in statements[0].upper()
        for term in ("DROP FUNCTION", "DISABLE TRIGGER", "ALTER TABLE", "GRANT ", "REVOKE ")
    )
    assert "gridcrew_suite_version_guard" not in statements[0]


def test_any_v3_history_blocks_downgrade_before_mutation() -> None:
    guard = MIGRATION.DOWNGRADE_GUARD
    assert "SELECT 1 FROM public.position_template_versions" in guard
    assert "schema_version=2" in guard
    assert "responsibilities#>>'{assembly,platform_source,version}'='3'" in guard
    assert "USING ERRCODE='23514'" in guard
    assert all(term not in guard.upper() for term in ("DELETE", "UPDATE", "STATUS", "TENANT_ID"))


@pytest.mark.parametrize("downgrade", [False, True])
def test_alembic_offline_emits_one_guarded_template_replacement_without_row_writes(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    monkeypatch.setenv(
        "GRIDCREW_DATABASE_URL", "postgresql+asyncpg://unused:unused@127.0.0.1:1/unused"
    )
    stream = io.StringIO()
    config = Config(ROOT / "migrations/alembic.ini")
    config.output_buffer = stream
    target = (
        MIGRATION.revision + ":" + MIGRATION.down_revision
        if downgrade
        else MIGRATION.down_revision + ":" + MIGRATION.revision
    )
    (command.downgrade if downgrade else command.upgrade)(config, target, sql=True)
    sql = stream.getvalue()
    assert sql.count("DO $migration$") == 1
    assert "public.gridcrew_validate_position_blueprint()" in sql
    assert "gridcrew_suite_version_guard" not in sql
    assert all(term not in sql for term in ("CREATE TABLE", "DROP TABLE", "DELETE FROM"))
    if downgrade:
        assert sql.index("file structure role v3 history prevents downgrade") < sql.index(
            "DO $migration$"
        )


@pytest.mark.parametrize("damage", ["declaration", "selection"])
def test_modified_historical_source_cannot_be_used_for_replacement(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    old = PREVIOUS.updated_template_body()
    marker = MIGRATION.DECLARATION if damage == "declaration" else MIGRATION.OLD_SELECTION
    monkeypatch.setattr(PREVIOUS, "updated_template_body", lambda: old.replace(marker, ""))
    with pytest.raises(ValueError, match="Unexpected original"):
        MIGRATION.updated_body()
