"""Bind the unused release run to the authorized replacement N02."""

# ruff: noqa: S608 -- fixed deployment identities only.
from importlib import import_module

revision = "0130_m3_scope_retest"
down_revision = "0129_m3_scope_pair"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0129_m3_scope_pair")
BASE = PREVIOUS.BASE
PILOT = (
    "gridcrew.server.m3.adr016.scope-retest.v1",
    "file_scope_retest",
    "b20ba310-db2b-51db-8938-e2f53b520a03",
)
FULL = PREVIOUS.FULL
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(*PILOT[:2]) + "\n$$;")
PRIMARY, STANDBY, _, _ = BASE.identities(PILOT[0])


def opening(stage: tuple[str, str, str], predecessor: tuple[str, str, str]) -> str:
    source, slot, run = stage
    primary, standby, _, _ = BASE.identities(source)
    return f"""
        CREATE OR REPLACE TRIGGER trg_m3_{slot} BEFORE INSERT ON evidence FOR EACH ROW
        WHEN (NEW.id IN ('{primary}','{standby}')) EXECUTE FUNCTION gridcrew_m3_judgment_opening(
            '{source}','{slot}','{run}','{predecessor[0]}','{predecessor[2]}','{primary}');
    """


def upgrade() -> None:
    assert SLOTS != PREVIOUS.SLOTS
    primary, standby, _, _ = BASE.identities(FULL[0])
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{FULL[2]}')
            OR EXISTS (SELECT 1 FROM evidence WHERE id IN ('{primary}','{standby}')) THEN
            RAISE EXCEPTION 'release run already bound' USING ERRCODE='23514';
        END IF; END $$;
        {SLOTS}
        {opening(PILOT, PREVIOUS.PILOT)}
        {opening(FULL, PILOT)}
        CREATE TRIGGER trg_m3_scope_retest_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ('{PRIMARY}','{STANDBY}'))
        EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ('{PRIMARY}','{STANDBY}'))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{PILOT[2]}') THEN
            RAISE EXCEPTION 'recorded retest prevents downgrade' USING ERRCODE='23514';
        END IF; END $$;
        {opening(FULL, PREVIOUS.PILOT)}
        DROP TRIGGER trg_m3_scope_retest_immutable ON evidence;
        DROP TRIGGER trg_m3_file_scope_retest ON evidence;
        {PREVIOUS.SLOTS}
    """)
