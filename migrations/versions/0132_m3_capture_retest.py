"""Bind the v58 capture retest to its closed predecessor and one first business request."""

# ruff: noqa: S608 -- only immutable migration constants enter the trigger definitions.
from importlib import import_module

revision = "0132_m3_capture_retest"
down_revision = "0131_m3_segmented_opening"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0131_m3_segmented_opening")
BASE = PREVIOUS.BASE
STAGE = (
    "gridcrew.server.m3.adr016.capture-retest.v1",
    "file_capture_retest",
    "b480ad31-142f-57ce-a3bf-7bf0ebf25929",
)
IDS = ", ".join(f"'{identity}'" for identity in BASE.identities(STAGE[0]))
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(*STAGE[:2]) + "\n$$;")


def upgrade() -> None:
    assert SLOTS != PREVIOUS.SLOTS
    opening = PREVIOUS.PREVIOUS.opening(STAGE, PREVIOUS.STAGE)
    BASE.DDL._execute(f"""
        {SLOTS}
        {opening}
        CREATE TRIGGER trg_m3_capture_retest_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({IDS}))
        EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS}))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{STAGE[2]}') THEN
            RAISE EXCEPTION 'recorded capture retest prevents downgrade' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_capture_retest_immutable ON evidence;
        DROP TRIGGER trg_m3_file_capture_retest ON evidence;
        {PREVIOUS.SLOTS}
    """)
