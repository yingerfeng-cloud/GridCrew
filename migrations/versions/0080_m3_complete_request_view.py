"""Admit complete requested-output messages without reinterpreting prior Suite history."""

from importlib import import_module

revision = "0080_m3_complete_request_view"
down_revision = "0079_m3_revision_source_bindings"
branch_labels = None
depends_on = None

FUNCTION = "gridcrew_suite_version_guard"
PREVIOUS = import_module("migrations.versions.0079_m3_revision_source_bindings")
OLD_CODE = PREVIOUS.NEW_CODE
NEW_CODE = "b6b578be442704b4aca0cee5289e3eb850d75cc2f2a0997dd8463d9f5cc44a3c"
OLD_CHECK = PREVIOUS.NEW_CHECK
NEW_CHECK = OLD_CHECK[:-1] + ",\n                    '" + NEW_CODE + "')"
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'='__NEW_CODE__') THEN
        RAISE EXCEPTION 'complete request view suite history prevents downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__NEW_CODE__", NEW_CODE)


def original_body() -> str:
    body: str = PREVIOUS.updated_body()
    if body.count(OLD_CHECK) != 1 or PREVIOUS.NEW_CODE != OLD_CODE:
        raise ValueError("Unexpected original complete-request-view scoring guard")
    return body


def updated_body() -> str:
    return original_body().replace(OLD_CHECK, NEW_CHECK, 1)


def upgrade() -> None:
    if NEW_CODE == "0" * 64:
        raise ValueError("The complete-request-view observer source has not been frozen")
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(helper.replacement_sql(FUNCTION, original_body(), updated_body()))


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    helper._execute(helper.replacement_sql(FUNCTION, updated_body(), original_body()))
