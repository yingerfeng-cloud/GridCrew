"""Admit the exact Prompt22 approval-duty input observer; preserve prior scoring rules."""

import re
from importlib import import_module

revision = "0097_m3_approval_prompt_suite"
down_revision = "0096_m3_native_prompt_suite"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0096_m3_native_prompt_suite")
FUNCTION = PREVIOUS.FUNCTION
OLD_CODE = PREVIOUS.NEW_CODE
NEW_CODE = "72401be4745fb2f955dd734c9fc18c4e5866fbf7a219d156e048c03196789321"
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
        raise ValueError("Unexpected complete 0096 Suite source")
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
        RAISE EXCEPTION 'approval prompt Suite history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__NEW_CODE__", NEW_CODE)


def require_frozen_source() -> None:
    if (
        re.fullmatch(r"[0-9a-f]{64}", NEW_CODE) is None
        or NEW_CODE == "0" * 64
        or NEW_CODE in OLD_CHECK
    ):
        raise ValueError("Approval-prompt scoring source has not been frozen")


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
