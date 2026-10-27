"""Admit authorized revision sources while preserving every existing Suite source pin."""

from importlib import import_module

revision = "0079_m3_revision_source_bindings"
down_revision = "0078_m3_required_fact_prompt"
branch_labels = None
depends_on = None

FUNCTION = "gridcrew_suite_version_guard"
PREVIOUS = import_module("migrations.versions.0078_m3_required_fact_prompt")
OLD_CODE = PREVIOUS.NEW_CODE
NEW_CODE = "b5d9a9e3f1d4467ab80c179f406ee586bc20ec1d854270764f264c2040feb7ee"
OLD_CHECK = PREVIOUS.NEW_CHECK
NEW_CHECK = OLD_CHECK[:-1] + ",\n                    '" + NEW_CODE + "')"
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'='__NEW_CODE__') THEN
        RAISE EXCEPTION 'revision source suite history prevents downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__NEW_CODE__", NEW_CODE)


def original_body() -> str:
    body: str = PREVIOUS.updated_body()
    if body.count(OLD_CHECK) != 1 or PREVIOUS.NEW_CODE != OLD_CODE:
        raise ValueError("Unexpected original revision-source scoring guard")
    return body


def updated_body() -> str:
    return original_body().replace(OLD_CHECK, NEW_CHECK, 1)


def upgrade() -> None:
    if NEW_CODE == "0" * 64:
        raise ValueError("The revision-source observer source has not been frozen")
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(helper.replacement_sql(FUNCTION, original_body(), updated_body()))


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    helper._execute(helper.replacement_sql(FUNCTION, updated_body(), original_body()))
