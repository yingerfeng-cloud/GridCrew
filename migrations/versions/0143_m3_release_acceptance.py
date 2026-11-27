"""Bind the conditional V58 release acceptance to its exact scope and original primary send."""

# ruff: noqa: S608 -- only this migration's pinned source, slot and run enter the DDL.
from importlib import import_module

revision = "0143_m3_release_acceptance"
down_revision = "0142_m3_release_sealing"
branch_labels = depends_on = None

PREVIOUS = import_module("migrations.versions.0142_m3_release_sealing")
BASE = PREVIOUS.BASE
STAGE = (
    "gridcrew.server.m3.adr017.file-release-acceptance.v1",
    "file_release_acceptance",
    "047864ee-acae-5fab-87fb-a1aa36884def",
)
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(*STAGE[:2]) + "\n$$;")
IDS = ", ".join(f"'{identity}'" for identity in BASE.identities(STAGE[0]))


def upgrade() -> None:
    opening = import_module("migrations.versions.0130_m3_scope_retest").opening
    assert SLOTS != PREVIOUS.SLOTS
    BASE.DDL._execute(f"""
        {SLOTS}
        {opening(STAGE, PREVIOUS.STAGE)}
        CREATE TRIGGER trg_m3_release_acceptance_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS}))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{STAGE[2]}') THEN
            RAISE EXCEPTION 'preserve the recorded V58 acceptance run' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_release_acceptance_immutable ON evidence;
        DROP TRIGGER trg_m3_file_release_acceptance ON evidence;
        {PREVIOUS.SLOTS}
    """)
