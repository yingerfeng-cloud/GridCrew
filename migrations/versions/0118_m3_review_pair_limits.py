"""Admit the bounded review prompt observer on the two frozen request manifests."""

from importlib import import_module

revision = "0118_m3_review_pair_limits"
down_revision = "0117_m3_historical_source_fields"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0117_m3_historical_source_fields")
DDL = PREVIOUS.DDL
FUNCTION = PREVIOUS.SUITES
OLD_CODE = PREVIOUS.SUITE.NEW_CODE
NEW_CODE = "a9a6ffb70f2b173bd26aad29728d6f3a05dd765ef5ff05e57c17b6507224e595"
OLD_LIST = PREVIOUS.SUITE.NEW_CHECK
NEW_LIST = OLD_LIST[:-1] + f",\n                    '{NEW_CODE}')"
CODE_FIELD = "NEW.snapshot->'rules'->>'scoring_code_checksum'"
OLD_MANIFEST_CHECK = f"{CODE_FIELD} IS DISTINCT FROM '{OLD_CODE}'"
NEW_MANIFEST_CHECK = f"({OLD_MANIFEST_CHECK} AND {CODE_FIELD} IS DISTINCT FROM '{NEW_CODE}')"


def original_body() -> str:
    return str(PREVIOUS.updated_body(FUNCTION))


def updated_body() -> str:
    body = original_body()
    if body.count(OLD_LIST) != 1 or body.count(OLD_MANIFEST_CHECK) != 2 or NEW_CODE in body:
        raise ValueError("Unexpected predecessor Suite scorer or request manifests")
    return body.replace(OLD_LIST, NEW_LIST, 1).replace(OLD_MANIFEST_CHECK, NEW_MANIFEST_CHECK, 2)


DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'='__CODE__') THEN
        RAISE EXCEPTION 'Bounded delivery review Suite history prevents downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__CODE__", NEW_CODE)


def upgrade() -> None:
    DDL._execute(DDL.replacement_sql(FUNCTION, original_body(), updated_body()))


def downgrade() -> None:
    DDL._execute(DOWNGRADE_GUARD)
    DDL._execute(DDL.replacement_sql(FUNCTION, updated_body(), original_body()))
