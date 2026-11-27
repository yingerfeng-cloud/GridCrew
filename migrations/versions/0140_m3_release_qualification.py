"""Install the approved V58 qualification after the verified N02 of the closed cohort."""

# ruff: noqa: S608 -- fixed deployment identities from this migration.
from importlib import import_module

revision = "0140_m3_release_qualification"
down_revision = "0139_m3_staged_qualification"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0139_m3_staged_qualification")
BASE = PREVIOUS.BASE
STAGE = (
    "gridcrew.server.m3.adr017.file-release-qualification.v1",
    "file_release_qualification",
    "891927eb-0fa5-5eb5-9ccb-fa0fa1ff2f4a",
)
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(*STAGE[:2]) + "\n$$;")
IDS = ", ".join(f"'{identity}'" for identity in BASE.identities(STAGE[0]))


def upgrade() -> None:
    builder = import_module("migrations.versions.0130_m3_scope_retest")
    assert SLOTS != PREVIOUS.SLOTS
    BASE.DDL._execute(f"""
        {SLOTS}
        {builder.opening(STAGE, PREVIOUS.STAGE)}
        CREATE TRIGGER trg_m3_release_qualification_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS}))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{STAGE[2]}') THEN
            RAISE EXCEPTION 'preserve the recorded release qualification' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_release_qualification_immutable ON evidence;
        DROP TRIGGER trg_m3_file_release_qualification ON evidence;
        {PREVIOUS.SLOTS}
    """)
