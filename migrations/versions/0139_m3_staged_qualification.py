"""Record the single approved V58 N02-first cohort after the sealed S09."""

# ruff: noqa: S608 -- only frozen migration constants enter the trigger definitions.
from importlib import import_module

revision = "0139_m3_staged_qualification"
down_revision = "0138_m3_withdrawal_receipt"
branch_labels = None
depends_on = None

PRIOR = import_module("migrations.versions.0137_m3_withdrawal_retest")
BASE = PRIOR.BASE
PREDECESSOR = PRIOR.PREVIOUS.STAGE
STAGE = (
    "gridcrew.server.m3.adr017.file-staged-qualification.v1",
    "file_staged_qualification",
    "876e734d-b546-5232-83e0-8206df5617b5",
)
IDS = ", ".join(f"'{identity}'" for identity in BASE.identities(STAGE[0]))
SLOTS = PRIOR.SLOTS.replace("\n$$;", ", " + BASE.slot_values(*STAGE[:2]) + "\n$$;")


def upgrade() -> None:
    builder = import_module("migrations.versions.0130_m3_scope_retest")
    opening = builder.opening(STAGE, PREDECESSOR)
    assert SLOTS != PRIOR.SLOTS and opening.count(PRIOR.ORDINARY) == 1
    BASE.DDL._execute(f"""
        {SLOTS}
        {opening.replace(PRIOR.ORDINARY, "gridcrew_m3_withdrawal_opening")}
        CREATE TRIGGER trg_m3_staged_qualification_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS}))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{STAGE[2]}') THEN
            RAISE EXCEPTION 'preserve the recorded staged qualification' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_staged_qualification_immutable ON evidence;
        DROP TRIGGER trg_m3_file_staged_qualification ON evidence;
        {PRIOR.SLOTS}
    """)
