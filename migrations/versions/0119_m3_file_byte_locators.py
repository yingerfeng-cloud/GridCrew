"""Admit the file byte-locator prompt observer on the same two request manifests."""

from importlib import import_module

revision = "0119_m3_file_byte_locators"
down_revision = "0118_m3_review_pair_limits"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0118_m3_review_pair_limits")
DDL = PREVIOUS.DDL
FUNCTION = PREVIOUS.FUNCTION
OLD_CODE = PREVIOUS.NEW_CODE
NEW_CODE = "dc836243b11bb1b12d15d88e0babe14e5397340268883d8aa4fd71fdaac3fac0"
OLD_LIST = PREVIOUS.NEW_LIST
NEW_LIST = OLD_LIST[:-1] + f",\n                    '{NEW_CODE}')"
CODE_FIELD = "NEW.snapshot->'rules'->>'scoring_code_checksum'"
OLD_MANIFEST_CHECK = PREVIOUS.NEW_MANIFEST_CHECK
NEW_MANIFEST_CHECK = f"({OLD_MANIFEST_CHECK} AND {CODE_FIELD} IS DISTINCT FROM '{NEW_CODE}')"


def original_body() -> str:
    return str(PREVIOUS.updated_body())


def updated_body() -> str:
    body = original_body()
    if body.count(OLD_LIST) != 1 or body.count(OLD_MANIFEST_CHECK) != 2 or NEW_CODE in body:
        raise ValueError("Unexpected predecessor Suite scorer or request manifests")
    return body.replace(OLD_LIST, NEW_LIST, 1).replace(OLD_MANIFEST_CHECK, NEW_MANIFEST_CHECK, 2)


DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'='__CODE__') THEN
        RAISE EXCEPTION 'File byte-locator Suite history prevents downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__CODE__", NEW_CODE)


def upgrade() -> None:
    DDL._execute(DDL.replacement_sql(FUNCTION, original_body(), updated_body()))


def downgrade() -> None:
    DDL._execute(DOWNGRADE_GUARD)
    DDL._execute(DDL.replacement_sql(FUNCTION, updated_body(), original_body()))
