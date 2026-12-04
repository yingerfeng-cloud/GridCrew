"""Admit reference-access views without reinterpreting prior Suite history."""

from importlib import import_module

revision = "0081_m3_reference_access_view"
down_revision = "0080_m3_complete_request_view"
branch_labels = None
depends_on = None

FUNCTION = "gridcrew_suite_version_guard"
PREVIOUS = import_module("migrations.versions.0080_m3_complete_request_view")
OLD_CODE = PREVIOUS.NEW_CODE
NEW_CODE = "3f43e5425f13f299e4880735b2d14ea90d19e52239ee8a368c8b3dce7af71d9e"
OLD_CHECK = PREVIOUS.NEW_CHECK
NEW_CHECK = OLD_CHECK[:-1] + ",\n                    '" + NEW_CODE + "')"
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'='__NEW_CODE__') THEN
        RAISE EXCEPTION 'reference access view suite history prevents downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__NEW_CODE__", NEW_CODE)


def original_body() -> str:
    body: str = PREVIOUS.updated_body()
    if body.count(OLD_CHECK) != 1 or PREVIOUS.NEW_CODE != OLD_CODE:
        raise ValueError("Unexpected original reference-access-view scoring guard")
    return body


def updated_body() -> str:
    return original_body().replace(OLD_CHECK, NEW_CHECK, 1)


def upgrade() -> None:
    if NEW_CODE == "0" * 64:
        raise ValueError("The reference-access-view observer source has not been frozen")
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(helper.replacement_sql(FUNCTION, original_body(), updated_body()))


def downgrade() -> None:
    if NEW_CODE == "0" * 64:
        raise ValueError("The reference-access-view observer source has not been frozen")
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    helper._execute(helper.replacement_sql(FUNCTION, updated_body(), original_body()))
