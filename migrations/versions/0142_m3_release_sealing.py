"""Bind the V58 sealing repair to one approved run after the replacement's N02."""

# ruff: noqa: S608 -- the approved identities are constants in this migration.
from importlib import import_module

revision = "0142_m3_release_sealing"
down_revision = "0141_m3_release_replacement"
branch_labels = depends_on = None

PREVIOUS = import_module("migrations.versions.0141_m3_release_replacement")
BASE = PREVIOUS.BASE
STAGE = (
    "gridcrew.server.m3.adr017.file-release-sealing.v1",
    "file_release_sealing",
    "9df677a2-ac09-59ee-9171-db2a408a40e5",
)
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(*STAGE[:2]) + "\n$$;")
IDS = ", ".join(f"'{identity}'" for identity in BASE.identities(STAGE[0]))


def upgrade() -> None:
    opening = import_module("migrations.versions.0130_m3_scope_retest").opening
    assert SLOTS != PREVIOUS.SLOTS
    BASE.DDL._execute(f"""
        {SLOTS}
        {opening(STAGE, PREVIOUS.STAGE)}
        CREATE TRIGGER trg_m3_release_sealing_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS}))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{STAGE[2]}') THEN
            RAISE EXCEPTION 'preserve the recorded V58 sealing run' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_release_sealing_immutable ON evidence;
        DROP TRIGGER trg_m3_file_release_sealing ON evidence;
        {PREVIOUS.SLOTS}
    """)
