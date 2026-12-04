"""Bind one v58 primary-model first use to all three rounds of the same evaluation."""

# ruff: noqa: S608 -- all deployment identities are constants of this revision.
from importlib import import_module

revision = "0131_m3_segmented_opening"
down_revision = "0130_m3_scope_retest"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0130_m3_scope_retest")
BASE = PREVIOUS.BASE
STAGE = (
    "gridcrew.server.m3.adr016.segmented-evaluation.v1",
    "file_segmented_evaluation",
    "abe3a564-c072-576e-993d-530f67c5d0f7",
)
IDS = ", ".join(f"'{identity}'" for identity in BASE.identities(STAGE[0]))
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(*STAGE[:2]) + "\n$$;")


def upgrade() -> None:
    assert SLOTS != PREVIOUS.SLOTS
    BASE.DDL._execute(SLOTS + PREVIOUS.opening(STAGE, PREVIOUS.FULL))
    BASE.DDL._execute(f"""
        CREATE TRIGGER trg_m3_segmented_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({IDS}))
        EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS}))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{STAGE[2]}') THEN
            RAISE EXCEPTION 'recorded segmented evaluation prevents downgrade'
                USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_segmented_immutable ON evidence;
        DROP TRIGGER trg_m3_file_segmented_evaluation ON evidence;
        {PREVIOUS.SLOTS}
    """)
