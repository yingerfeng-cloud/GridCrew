"""Admit one exact observer source while retaining every historical Suite scoring pin."""

from importlib import import_module

revision = "0074_m3_typed_structure_suite"
down_revision = "0073_m3_file_structure_roles"
branch_labels = None
depends_on = None

FUNCTION = "gridcrew_suite_version_guard"
OLD_CODE = "039a347b39b3aa922f7e771ab36bbe8819db2d1395ef4c5c2efc6e1171948840"
NEW_CODE = "2b1775e932f37d1670e3a6d2943d24fafad96772c946b447aa585f41bdf1b568"
OLD_CHECK = """AND NEW.snapshot->'rules'->>'scoring_code_checksum' IN (
                    'd02c0020fcd332394c2ddde873889b7368faf0eb7989698c6a5e2d7c507dca0d',
                    '1fc9bbfeff0b886178d171fe5b4266973e127b18e1f0ffeb6610b5c42156d3dc',
                    'b7d77409922ca36472acf7907f6c173e7d1c8f982514b8eadba9fbc6b855fe12',
                    'b4650aa9d7700fa1213df539424b748ca3cad01381b23a1b8f2b1a8ccd239258',
                    'ebc31d309ddede9ea7f19560533d797d66d2346f5542a0a6e7bb8c6bc71c1767',
                    '039a347b39b3aa922f7e771ab36bbe8819db2d1395ef4c5c2efc6e1171948840')"""
NEW_CHECK = """AND NEW.snapshot->'rules'->>'scoring_code_checksum' IN (
                    'd02c0020fcd332394c2ddde873889b7368faf0eb7989698c6a5e2d7c507dca0d',
                    '1fc9bbfeff0b886178d171fe5b4266973e127b18e1f0ffeb6610b5c42156d3dc',
                    'b7d77409922ca36472acf7907f6c173e7d1c8f982514b8eadba9fbc6b855fe12',
                    'b4650aa9d7700fa1213df539424b748ca3cad01381b23a1b8f2b1a8ccd239258',
                    'ebc31d309ddede9ea7f19560533d797d66d2346f5542a0a6e7bb8c6bc71c1767',
                    '039a347b39b3aa922f7e771ab36bbe8819db2d1395ef4c5c2efc6e1171948840',
                    '2b1775e932f37d1670e3a6d2943d24fafad96772c946b447aa585f41bdf1b568')"""
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'=
            '2b1775e932f37d1670e3a6d2943d24fafad96772c946b447aa585f41bdf1b568') THEN
        RAISE EXCEPTION 'typed structure suite history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""


def original_body() -> str:
    previous = import_module("migrations.versions.0072_m3_observer_source_suite")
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
