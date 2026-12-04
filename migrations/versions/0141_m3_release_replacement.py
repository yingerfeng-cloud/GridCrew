"""Bind the approved V58 replacement to the previous qualification's verified N02."""

# ruff: noqa: S608 -- deployment identities are fixed in this revision.
from importlib import import_module

revision = "0141_m3_release_replacement"
down_revision = "0140_m3_release_qualification"
branch_labels = depends_on = None

PREVIOUS = import_module("migrations.versions.0140_m3_release_qualification")
BASE = PREVIOUS.BASE
STAGE = (
    "gridcrew.server.m3.adr017.file-release-replacement.v1",
    "file_release_replacement",
    "38aff8d9-5db3-51c0-8c8f-b5673ceb9312",
)
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(*STAGE[:2]) + "\n$$;")
IDS = ", ".join(f"'{identity}'" for identity in BASE.identities(STAGE[0]))


def upgrade() -> None:
    builder = import_module("migrations.versions.0130_m3_scope_retest")
    assert SLOTS != PREVIOUS.SLOTS
    BASE.DDL._execute(f"""
        {SLOTS}
        {builder.opening(STAGE, PREVIOUS.STAGE)}
        CREATE TRIGGER trg_m3_release_replacement_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS}))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{STAGE[2]}') THEN
            RAISE EXCEPTION 'preserve the recorded V58 replacement' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_release_replacement_immutable ON evidence;
        DROP TRIGGER trg_m3_file_release_replacement ON evidence;
        {PREVIOUS.SLOTS}
    """)
