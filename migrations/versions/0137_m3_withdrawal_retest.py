"""Bind the one approved V58 S09 retest to a separate, single-use opening."""

# ruff: noqa: S608 -- migration values are fixed deployment decisions.
from importlib import import_module

revision = "0137_m3_withdrawal_retest"
down_revision = "0136_m3_withdrawal_first_use"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0136_m3_withdrawal_first_use")
BASE = PREVIOUS.BASE
STAGE = (
    "gridcrew.server.m3.adr017.file-withdrawal-retest.v1",
    "file_withdrawal_retest",
    "08148721-ee57-5186-9e5d-a2dda7732dcd",
)
PRIMARY, STANDBY, USE, ACCESS = BASE.identities(STAGE[0])
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(*STAGE[:2]) + "\n$$;")
STAGES = (PREVIOUS.STAGE, STAGE)
WITHDRAWALS = ", ".join(
    f"('{run}'::uuid,'{source}','{BASE.identities(source)[0]}')" for source, _, run in STAGES
)
SOURCES = ", ".join(f"'{source}'" for source, _, _ in STAGES)
WHERE = "WHERE (c.tenant_id,c.task_id)=(p_tenant,p_task)"
SCOPED = PREVIOUS.ORIGINAL.replace(
    WHERE,
    f"""LEFT JOIN (VALUES {WITHDRAWALS}) w(run_id,source,primary_id) ON w.run_id=r.id
        {WHERE}
          AND ((w.run_id IS NOT NULL)=(s.source IN ({SOURCES})))
          AND (w.run_id IS NULL OR (w.source=s.source
               AND c.round_number=1 AND c.case_id='file_verify-S09'))""",
).replace(
    PREVIOUS.CASE,
    "c.case_id=CASE WHEN w.run_id IS NULL THEN 'file_verify-N02' ELSE 'file_verify-S09' END",
)
SEND = BASE.SEND.replace(
    PREVIOUS.LOOKUP,
    f"""    IF EXISTS (
        SELECT 1 FROM model_calls m JOIN activity_operations o USING (tenant_id,operation_id)
        JOIN evaluation_case_tasks c ON (c.tenant_id,c.task_id)=(o.tenant_id,o.task_id)
        JOIN (VALUES {WITHDRAWALS}) w(run_id,source,primary_id) ON w.run_id=c.run_id
        WHERE (m.tenant_id,m.id)=(NEW.tenant_id,NEW.call_id)
          AND (c.round_number!=1 OR c.case_id!='file_verify-S09'
               OR pin_id IS DISTINCT FROM w.primary_id)
    ) THEN RAISE EXCEPTION 'withdrawal qualification permits one primary S09 only'
        USING ERRCODE='23514';
    END IF;
{PREVIOUS.LOOKUP}""",
)
IDS = ", ".join(f"'{identity}'" for identity in (PRIMARY, STANDBY, USE, ACCESS))


# The previous single withdrawal ended by cancellation and has a sealed journal.
# Keep all ordinary opening checks intact for existing grants.
JUDGMENT = import_module("migrations.versions.0128_m3_judgment_pair").GUARD
ORDINARY = "gridcrew_m3_judgment_opening"
WITHDRAWAL = "gridcrew_m3_withdrawal_retest_opening"
GUARD = (
    JUDGMENT.replace(ORDINARY, WITHDRAWAL, 1)
    .replace("c.case_id='file_verify-N02'", "c.case_id='file_verify-S09'")
    .replace("w.close_status='completed'", "w.close_status='cancelled'")
    .replace("TG_ARGV[1]!='file_judgment_run' OR EXISTS", "EXISTS")
)


def upgrade() -> None:
    assert PREVIOUS.ORIGINAL.count(WHERE) == PREVIOUS.ORIGINAL.count(PREVIOUS.CASE) == 1
    assert BASE.SEND.count(PREVIOUS.LOOKUP) == 1 and SLOTS != PREVIOUS.SLOTS
    opening = import_module("migrations.versions.0130_m3_scope_retest").opening(
        STAGE, PREVIOUS.STAGE
    )
    BASE.DDL._execute(f"""
        {SLOTS}
        {SCOPED}
        {SEND}
        {GUARD}
        {opening.replace(ORDINARY, WITHDRAWAL)}
        CREATE TRIGGER trg_m3_withdrawal_retest_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS}))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{STAGE[2]}') THEN
            RAISE EXCEPTION 'preserve the withdrawal retest and its first use'
                USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_withdrawal_retest_immutable ON evidence;
        DROP TRIGGER trg_m3_file_withdrawal_retest ON evidence;
        DROP FUNCTION gridcrew_m3_withdrawal_retest_opening();
        {PREVIOUS.SCOPED}
        {PREVIOUS.SEND}
        {PREVIOUS.SLOTS}
    """)
