"""Pin the two approved v58 Runs to their predecessor and scoped first business request."""

# ruff: noqa: S608 -- only fixed deployment identities enter the trigger definitions.
from importlib import import_module

revision = "0129_m3_scope_pair"
down_revision = "0128_m3_judgment_pair"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0128_m3_judgment_pair")
BASE = PREVIOUS.BASE
PILOT = (
    "gridcrew.server.m3.adr016.scope-pilot.v1",
    "file_scope_pilot",
    "86bc809f-245b-58c3-96cc-1319e5d0607f",
)
FULL = (
    "gridcrew.server.m3.adr016.scope-run.v1",
    "file_scope_run",
    "ffc7b0a9-3f6d-5749-96f4-8a6e6f7f06bd",
)
STAGES = (PILOT, FULL)
SLOTS = PREVIOUS.SLOTS.replace(
    "\n$$;",
    ", " + ", ".join(BASE.slot_values(source, slot) for source, slot, _ in STAGES) + "\n$$;",
)
IDS = ", ".join(f"'{v}'" for source, _, _ in STAGES for v in BASE.identities(source))
OLD_GUARD = PREVIOUS.GUARD.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
GUARD = OLD_GUARD.replace(
    "TG_ARGV[1]!='file_judgment_run'", "TG_ARGV[1] NOT IN ('file_judgment_run','file_scope_run')"
)


def upgrade() -> None:
    assert SLOTS != PREVIOUS.SLOTS and GUARD != OLD_GUARD
    statements = [SLOTS, GUARD]
    # The previous pilot completed. Its conditional full Run was never registered.
    predecessor = PREVIOUS.PILOT
    for source, slot, run in STAGES:
        primary, standby, _, _ = BASE.identities(source)
        statements.append(f"""
            CREATE TRIGGER trg_m3_{slot} BEFORE INSERT ON evidence FOR EACH ROW
            WHEN (NEW.id IN ('{primary}','{standby}'))
            EXECUTE FUNCTION gridcrew_m3_judgment_opening(
                '{source}','{slot}','{run}','{predecessor[0]}','{predecessor[2]}','{primary}');
        """)
        predecessor = (source, slot, run)
    statements.append(f"""
        CREATE TRIGGER trg_m3_scope_pair_immutable BEFORE UPDATE OR DELETE ON evidence FOR EACH ROW
        WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)
    BASE.DDL._execute("\n".join(statements))


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS})) THEN
            RAISE EXCEPTION 'recorded scope opening prevents downgrade' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_scope_pair_immutable ON evidence;
        DROP TRIGGER trg_m3_file_scope_run ON evidence;
        DROP TRIGGER trg_m3_file_scope_pilot ON evidence;
    """)
    BASE.DDL._execute(OLD_GUARD)
    BASE.DDL._execute(PREVIOUS.SLOTS)
