"""Admit one exact observer source while retaining every historical Suite scoring pin."""

from importlib import import_module

revision = "0076_m3_prompt_parameter_suite"
down_revision = "0075_m3_file_v2_result_graph"
branch_labels = None
depends_on = None

FUNCTION = "gridcrew_suite_version_guard"
OLD_CODE = "2b1775e932f37d1670e3a6d2943d24fafad96772c946b447aa585f41bdf1b568"
NEW_CODE = "7e7d76a468f6a8a78621f85d9eb963dd5bc00d53ca732f4b3111654e8dd85b48"
PREVIOUS = import_module("migrations.versions.0074_m3_typed_structure_suite")
OLD_CHECK = PREVIOUS.NEW_CHECK
NEW_CHECK = OLD_CHECK[:-1] + ",\n                    '" + NEW_CODE + "')"
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'=
            '7e7d76a468f6a8a78621f85d9eb963dd5bc00d53ca732f4b3111654e8dd85b48') THEN
        RAISE EXCEPTION 'prompt parameter suite history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""


def original_body() -> str:
    previous = PREVIOUS
    body: str = previous.updated_body()
    if body.count(OLD_CHECK) != 1 or previous.NEW_CODE != OLD_CODE:
        raise ValueError("Unexpected original observer source suite scoring source")
    return body


def updated_body() -> str:
    return original_body().replace(OLD_CHECK, NEW_CHECK)


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(helper.replacement_sql(FUNCTION, original_body(), updated_body()))


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    helper._execute(helper.replacement_sql(FUNCTION, updated_body(), original_body()))
