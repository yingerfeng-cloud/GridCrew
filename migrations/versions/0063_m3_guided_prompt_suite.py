"""Admit the exact guided-prompt input verifier while preserving older suite pins."""

from importlib import import_module

revision = "0063_m3_guided_prompt_suite"
down_revision = "0062_m3_estimated_decision_graph"
branch_labels = None
depends_on = None

OLD_CODE = "d02c0020fcd332394c2ddde873889b7368faf0eb7989698c6a5e2d7c507dca0d"
NEW_CODE = "1fc9bbfeff0b886178d171fe5b4266973e127b18e1f0ffeb6610b5c42156d3dc"
OLD_CHECK = """AND NEW.snapshot->'rules'->>'scoring_code_checksum' =
                    'd02c0020fcd332394c2ddde873889b7368faf0eb7989698c6a5e2d7c507dca0d'"""
NEW_CHECK = """AND NEW.snapshot->'rules'->>'scoring_code_checksum' IN (
                    'd02c0020fcd332394c2ddde873889b7368faf0eb7989698c6a5e2d7c507dca0d',
                    '1fc9bbfeff0b886178d171fe5b4266973e127b18e1f0ffeb6610b5c42156d3dc')"""
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM suite_versions WHERE snapshot->'rules'->>'scoring_code_checksum'=
        '1fc9bbfeff0b886178d171fe5b4266973e127b18e1f0ffeb6610b5c42156d3dc') THEN
        RAISE EXCEPTION 'guided prompt suite history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""


def original_body() -> str:
    ddl = import_module("migrations.versions.0056_m3_usage_suite_rules").UPGRADE
    body: str = ddl.split("AS $$", 1)[1].split("$$;", 1)[0]
    if body.count(OLD_CHECK) != 1:
        raise ValueError("Unexpected original frozen suite scoring source")
    return body


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    old = original_body()
    helper._execute(
        helper.replacement_sql(
            "gridcrew_suite_version_guard", old, old.replace(OLD_CHECK, NEW_CHECK)
        )
    )


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    old = original_body()
    helper._execute(
        helper.replacement_sql(
            "gridcrew_suite_version_guard", old.replace(OLD_CHECK, NEW_CHECK), old
        )
    )
