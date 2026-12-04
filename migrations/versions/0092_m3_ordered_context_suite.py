"""Admit the ordered-context scorer while retaining the complete 0091 Suite/input guards."""

import re
from importlib import import_module

revision = "0092_m3_ordered_context_suite"
down_revision = "0091_m3_prior_fault_inputs"
branch_labels = None
depends_on = None

FUNCTION = "gridcrew_suite_version_guard"
PREVIOUS = import_module("migrations.versions.0091_m3_prior_fault_inputs")
BUSINESS = PREVIOUS.PREVIOUS
OLD_CODE = PREVIOUS.NEW_CODE
NEW_CODE = "7a9fca9337d6e2d045c568bba04c44f8d6feb22dd73cfb78149c0c3431c749f8"
OLD_CHECK = (
    BUSINESS.SUITE.NEW_CHECK[:-1]
    + ",\n                    '"
    + BUSINESS.NEW_CODE
    + "',\n                    '"
    + OLD_CODE
    + "')"
)
NEW_CHECK = OLD_CHECK[:-1] + ",\n                    '" + NEW_CODE + "')"
OLD_PRIOR_CHECK = (
    "NEW.snapshot->'rules'->>'scoring_code_checksum' IS DISTINCT FROM '" + OLD_CODE + "'"
)
NEW_PRIOR_CHECK = (
    "("
    + OLD_PRIOR_CHECK
    + " AND NEW.snapshot->'rules'->>'scoring_code_checksum' IS DISTINCT FROM '"
    + NEW_CODE
    + "')"
)


def original_body() -> str:
    body = str(PREVIOUS.updated_body(FUNCTION))
    if body.count(OLD_CHECK) != 1 or body.count(OLD_PRIOR_CHECK) != 1:
        raise ValueError("Unexpected complete 0091 Suite scoring gates")
    if NEW_CODE in body:
        raise ValueError("Ordered-context scorer already occurs in the historical Suite source")
    return body


def updated_body() -> str:
    return (
        original_body()
        .replace(OLD_CHECK, NEW_CHECK, 1)
        .replace(OLD_PRIOR_CHECK, NEW_PRIOR_CHECK, 1)
    )


def unchanged_guards_sql() -> str:
    """Read-only whole-source assertions; Dataset/CaseInput functions are never replaced."""
    checks = []
    for name in PREVIOUS.FUNCTIONS:
        if name == FUNCTION:
            continue
        expected = str(PREVIOUS.updated_body(name))
        if "$ordered_expected$" in expected:
            raise ValueError("Unexpected historical guard delimiter")
        checks.append(
            f"""
        SELECT p.prosrc INTO original FROM pg_proc p
            WHERE p.oid='public.{name}()'::regprocedure;
        IF original IS DISTINCT FROM $ordered_expected${expected}$ordered_expected$ THEN
            RAISE EXCEPTION 'Unexpected complete 0091 Dataset or CaseInput guard'
                USING ERRCODE='23514';
        END IF;
"""  # noqa: S608 -- fixed historical function names and source literals
        )
    if len(checks) != 2:
        raise ValueError("Expected the unchanged 0091 Dataset and CaseInput guards")
    return (
        "DO $ordered_guards$ DECLARE original text; BEGIN\n"
        + "".join(checks)
        + "END $ordered_guards$;"
    )


DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'='__NEW_CODE__') THEN
        RAISE EXCEPTION 'ordered context Suite history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__NEW_CODE__", NEW_CODE)


def require_frozen_source() -> None:
    if re.fullmatch(r"[0-9a-f]{64}", NEW_CODE) is None or NEW_CODE in {"0" * 64, OLD_CODE}:
        raise ValueError("Ordered-context scoring source has not been frozen")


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
