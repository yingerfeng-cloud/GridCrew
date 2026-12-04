"""Give the sealed V58 supplement one replacement with the same verified sources."""

# ruff: noqa: S608 -- fixed identities from the approved deployment.
from importlib import import_module

from alembic import op

revision = "0147_m3_v58_supplement_retry"
down_revision = "0146_m3_v58_supplement"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0146_m3_v58_supplement")
BASE = PREVIOUS.BASE
ORIGINAL = PREVIOUS.ORIGINAL
STAGE = (
    "gridcrew.server.m3.adr017.file-release-supplement-replacement.v1",
    "file_release_supplement_replacement",
    "72f0dc5c-ba3c-54d6-8247-59b6f673dd2f",
)
SOURCE, SLOT, RUN = STAGE
RUNS = f"'{PREVIOUS.RUN}','{RUN}'"
IDS = ", ".join(f"'{identity}'" for identity in BASE.identities(SOURCE))
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(SOURCE, SLOT) + "\n$$;")
SOURCE_FENCE = f"AND ((r.id='{PREVIOUS.RUN}')=(s.source='{PREVIOUS.STAGE[0]}'))"
SCOPED = PREVIOUS.SCOPED.replace(
    SOURCE_FENCE, f"{SOURCE_FENCE}\n          AND ((r.id='{RUN}')=(s.source='{SOURCE}'))", 1
).replace(f"CASE WHEN r.id='{PREVIOUS.RUN}'", f"CASE WHEN r.id IN ({RUNS})", 1)
EQUIVALENT = PREVIOUS.EQUIVALENT.split("CREATE FUNCTION gridcrew_v58_supplement_registration()", 1)[
    0
].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
SOURCE_CHECK = PREVIOUS.SOURCE_CHECK.replace(
    f"anchor.id<>'{PREVIOUS.RUN}'", f"anchor.id NOT IN ({RUNS})", 1
)
GRAPH = PREVIOUS.GRAPH.replace(
    f"(r.run_id,c.run_id)=('{PREVIOUS.RUN}'::uuid,'{ORIGINAL}'::uuid)",
    f"r.run_id IN ({RUNS}) AND c.run_id='{ORIGINAL}'::uuid",
    1,
)


def upgrade() -> None:
    assert SLOTS != PREVIOUS.SLOTS and SCOPED != PREVIOUS.SCOPED
    assert SOURCE_CHECK != PREVIOUS.SOURCE_CHECK and GRAPH != PREVIOUS.GRAPH
    opening = import_module("migrations.versions.0130_m3_scope_retest").opening
    BASE.DDL._execute(f"""
        {SLOTS}
        {SCOPED}
        {opening(STAGE, PREVIOUS.FIRST.STAGE)}
        {EQUIVALENT.replace(f"target.id='{PREVIOUS.RUN}'", f"target.id IN ({RUNS})", 1)}
        CREATE TRIGGER v58_supplement_replacement_registration BEFORE INSERT ON evaluation_runs
        FOR EACH ROW WHEN (NEW.id='{RUN}') EXECUTE FUNCTION gridcrew_v58_supplement_registration();
        CREATE TRIGGER trg_m3_v58_replacement_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)
    op.execute(SOURCE_CHECK)
    op.execute(GRAPH)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS}))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{RUN}') THEN
            RAISE EXCEPTION 'preserve the approved V58 replacement' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_v58_replacement_immutable ON evidence;
        DROP TRIGGER trg_m3_{SLOT} ON evidence;
        DROP TRIGGER v58_supplement_replacement_registration ON evaluation_runs;
        {PREVIOUS.SCOPED}
        {PREVIOUS.SLOTS}
        {EQUIVALENT}
    """)
    op.execute(PREVIOUS.SOURCE_CHECK)
    op.execute(PREVIOUS.GRAPH)
