"""Admit the exact lossless-fragment input verifier without changing suite thresholds."""

from importlib import import_module

revision = "0069_m3_fragment_context_suite"
down_revision = "0068_m3_publication_environment"
branch_labels = None
depends_on = None

FUNCTION = "gridcrew_suite_version_guard"
OLD_CODE = "1fc9bbfeff0b886178d171fe5b4266973e127b18e1f0ffeb6610b5c42156d3dc"
NEW_CODE = "b7d77409922ca36472acf7907f6c173e7d1c8f982514b8eadba9fbc6b855fe12"
OLD_CHECK = """AND NEW.snapshot->'rules'->>'scoring_code_checksum' IN (
                    'd02c0020fcd332394c2ddde873889b7368faf0eb7989698c6a5e2d7c507dca0d',
                    '1fc9bbfeff0b886178d171fe5b4266973e127b18e1f0ffeb6610b5c42156d3dc')"""
NEW_CHECK = """AND NEW.snapshot->'rules'->>'scoring_code_checksum' IN (
                    'd02c0020fcd332394c2ddde873889b7368faf0eb7989698c6a5e2d7c507dca0d',
                    '1fc9bbfeff0b886178d171fe5b4266973e127b18e1f0ffeb6610b5c42156d3dc',
                    'b7d77409922ca36472acf7907f6c173e7d1c8f982514b8eadba9fbc6b855fe12')"""
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'=
            'b7d77409922ca36472acf7907f6c173e7d1c8f982514b8eadba9fbc6b855fe12') THEN
        RAISE EXCEPTION 'fragment context suite history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""


def original_body() -> str:
    previous = import_module("migrations.versions.0063_m3_guided_prompt_suite")
    body: str = previous.original_body()
    if body.count(previous.OLD_CHECK) != 1:
        raise ValueError("Unexpected original guided suite scoring source")
    body = body.replace(previous.OLD_CHECK, previous.NEW_CHECK)
    if body.count(OLD_CHECK) != 1:
        raise ValueError("Unexpected original fragment suite scoring source")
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
