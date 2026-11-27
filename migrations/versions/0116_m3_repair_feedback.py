"""Admit the verified v2 structural repair message for native argument decisions."""

import re
from importlib import import_module

revision = "0116_m3_repair_feedback"
down_revision = "0115_m3_review_plan_inputs"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0115_m3_review_plan_inputs")
FUNCTION = PREVIOUS.FUNCTION
OLD_CODE = PREVIOUS.NEW_CODE
NEW_CODE = "4e04f066189b6c454b8febe6b9fe37c2c5a024b32c6d2f68a4dd9b9c32dcd08c"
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
    body = str(PREVIOUS.updated_body())
    if body.count(OLD_CHECK) != 1 or body.count(OLD_PRIOR_CHECK) != 1 or NEW_CODE in body:
        raise ValueError("Unexpected complete 0115 Suite source")
    return body


def updated_body() -> str:
    return (
        original_body()
        .replace(OLD_CHECK, NEW_CHECK, 1)
        .replace(OLD_PRIOR_CHECK, NEW_PRIOR_CHECK, 1)
    )


def unchanged_guards_sql() -> str:
    return str(PREVIOUS.unchanged_guards_sql())


DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'='__NEW_CODE__') THEN
        RAISE EXCEPTION 'Versioned structural repair Suite history prevents downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__NEW_CODE__", NEW_CODE)


def require_frozen_source() -> None:
    if (
        re.fullmatch(r"[0-9a-f]{64}", NEW_CODE) is None
        or NEW_CODE == "0" * 64
        or NEW_CODE in OLD_CHECK
    ):
        raise ValueError("Structural repair scoring source has not been frozen")


def upgrade() -> None:
    require_frozen_source()
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(unchanged_guards_sql())
    helper._execute(helper.replacement_sql(FUNCTION, original_body(), updated_body()))


def downgrade() -> None:
    require_frozen_source()
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    helper._execute(unchanged_guards_sql())
    helper._execute(helper.replacement_sql(FUNCTION, updated_body(), original_body()))
