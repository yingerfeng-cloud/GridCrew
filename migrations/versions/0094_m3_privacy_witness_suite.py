"""Admit the exact privacy-witness scorer without rewriting historical Suite facts."""

import re
from importlib import import_module

revision = "0094_m3_privacy_witness_suite"
down_revision = "0093_m3_role_boundaries_v4"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0093_m3_role_boundaries_v4")
FUNCTION = PREVIOUS.FUNCTION_SUITE
OLD_CODE = PREVIOUS.NEW_CODE
NEW_CODE = "8461885313e12c5dc7b058b3ec3727f2e840f3861175af61c9898ad0344507f5"
OLD_CHECK = PREVIOUS.NEW_CHECK
NEW_CHECK = OLD_CHECK[:-1] + ",\n                    '" + NEW_CODE + "')"
OLD_PRIOR_CHECK = PREVIOUS.NEW_PRIOR_CHECK
NEW_PRIOR_CHECK = (
    "("
    + OLD_PRIOR_CHECK
    + " AND NEW.snapshot->'rules'->>'scoring_code_checksum' IS DISTINCT FROM '"
    + NEW_CODE
    + "')"
)


def original_body() -> str:
    body = str(PREVIOUS.updated_suite_body())
    if body.count(OLD_CHECK) != 1 or body.count(OLD_PRIOR_CHECK) != 1 or NEW_CODE in body:
        raise ValueError("Unexpected complete 0093 Suite source")
    return body


def updated_body() -> str:
    # The historical guard has no rules exact-key restriction. The service's
    # dynamic observer/witness checksums need no SQL field-shape relaxation.
    return (
        original_body()
        .replace(OLD_CHECK, NEW_CHECK, 1)
        .replace(OLD_PRIOR_CHECK, NEW_PRIOR_CHECK, 1)
    )


def unchanged_guards_sql() -> str:
    """Assert the complete historical Dataset/CaseInput sources without replacing them."""
    return str(PREVIOUS.SUITE.unchanged_guards_sql())


DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'='__NEW_CODE__') THEN
        RAISE EXCEPTION 'privacy witness Suite history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__NEW_CODE__", NEW_CODE)


def require_frozen_source() -> None:
    if (
        re.fullmatch(r"[0-9a-f]{64}", NEW_CODE) is None
        or NEW_CODE == "0" * 64
        or NEW_CODE in OLD_CHECK
    ):
        raise ValueError("Privacy-witness scoring source has not been frozen")


def upgrade() -> None:
    require_frozen_source()
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    before, after = original_body(), updated_body()
    helper._execute(unchanged_guards_sql())
    helper._execute(helper.replacement_sql(FUNCTION, before, after))


def downgrade() -> None:
    require_frozen_source()
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    before, after = original_body(), updated_body()
    helper._execute(DOWNGRADE_GUARD)
    helper._execute(unchanged_guards_sql())
    helper._execute(helper.replacement_sql(FUNCTION, after, before))
