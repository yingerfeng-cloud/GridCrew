"""Serialize the two v58 openings without asking the runtime to update immutable Evidence."""

from importlib import import_module

revision = "0124_m3_first_use_lock"
down_revision = "0123_m3_zero_send_replacement"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0123_m3_zero_send_replacement")
BODY = PREVIOUS.GUARD.split("CREATE TRIGGER", 1)[0].replace(
    "CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1
)
ROW_LOCK = f"PERFORM 1 FROM evidence WHERE id='{PREVIOUS.OLD_PRIMARY}' FOR UPDATE;"
SHARED_LOCK = (
    "PERFORM pg_advisory_xact_lock(hashtextextended('m3-first-use:' || "
    f"'{PREVIOUS.OLD_PRIMARY}', 0));\n"
    f"    PERFORM 1 FROM evidence WHERE id='{PREVIOUS.OLD_PRIMARY}';"
)


def upgrade() -> None:
    assert BODY.count(ROW_LOCK) == 1
    PREVIOUS.BASE.DDL._execute(BODY.replace(ROW_LOCK, SHARED_LOCK))


def downgrade() -> None:
    PREVIOUS.BASE.DDL._execute(BODY)
