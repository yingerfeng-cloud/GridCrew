"""Admit the exact catalog-argument observer; keep all prior Suite guards and history."""

import re
from importlib import import_module

revision = "0109_m3_native_argument_keys"
down_revision = "0108_m3_file_v3_roles"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0108_m3_file_v3_roles")
FUNCTION = PREVIOUS.FUNCTION
OLD_CODE = PREVIOUS.NEW_CODE
NEW_CODE = "985f500b47f3fbd1c7a65e55d67cc40115ab5d3c05a001a7e0076d5406215b6e"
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
        raise ValueError("Unexpected complete 0108 Suite source")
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
        RAISE EXCEPTION 'catalog-argument Suite history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__NEW_CODE__", NEW_CODE)


def require_frozen_source() -> None:
    if (
        re.fullmatch(r"[0-9a-f]{64}", NEW_CODE) is None
        or NEW_CODE == "0" * 64
        or NEW_CODE in OLD_CHECK
    ):
        raise ValueError("Catalog-argument scoring source has not been frozen")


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
