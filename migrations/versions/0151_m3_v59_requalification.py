"""Allow exactly the authorized replacement V59 cohort."""

# ruff: noqa: S608 -- fixed deployment identities only.
from importlib import import_module

revision = "0151_m3_v59_requalification"
down_revision = "0150_m3_v59_qualification"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0150_m3_v59_qualification")
BASE = PREVIOUS.BASE
STAGE = (
    "gridcrew.server.m3.adr017.rollout-requalification.v1",
    "rollout_requalification",
    "76eade9e-597f-56f8-9b67-e4a344d4e9b0",
)
SOURCE, SLOT, RUN = STAGE
ORIGINAL = PREVIOUS.RUN
KEY = "adr017-v59-final-requalification-20261128"
IDS = ", ".join(f"'{identity}'" for identity in BASE.identities(SOURCE))
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(SOURCE, SLOT) + "\n$$;")
BASIS = PREVIOUS.BASIS.replace(
    PREVIOUS.ANCHOR,
    PREVIOUS.ANCHOR + f"\n          AND ((r.id='{RUN}')=(s.source='{SOURCE}'))",
    1,
)
REGISTRATION = (
    PREVIOUS.REGISTRATION.replace("v59_full_registration", "v59_requalification_registration")
    .replace(PREVIOUS.RUN, RUN)
    .replace(PREVIOUS.ORIGINAL, ORIGINAL)
    .replace(PREVIOUS.KEY, KEY)
)


def upgrade() -> None:
    opening = import_module("migrations.versions.0130_m3_scope_retest").opening
    BASE.DDL._execute(f"""
        {SLOTS}
        {BASIS}
        {opening(STAGE, PREVIOUS.STAGE)}
        {REGISTRATION}
        CREATE TRIGGER trg_m3_rollout_requalification_immutable
        BEFORE UPDATE OR DELETE ON evidence FOR EACH ROW
        WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS}))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{RUN}') THEN
            RAISE EXCEPTION 'preserve the approved V59 qualification' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_rollout_requalification_immutable ON evidence;
        DROP TRIGGER trg_m3_{SLOT} ON evidence;
        DROP TRIGGER v59_requalification_registration ON evaluation_runs;
        DROP FUNCTION gridcrew_m3_v59_requalification_registration();
        {PREVIOUS.BASIS}
        {PREVIOUS.SLOTS}
    """)
