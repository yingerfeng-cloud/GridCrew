"""Allow one primary business send for the approved v58 withdrawal Task."""

# ruff: noqa: S608 -- SQL identifiers and values below are immutable migration constants.
from importlib import import_module

revision = "0136_m3_withdrawal_first_use"
down_revision = "0135_m3_result_correction"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0132_m3_capture_retest")
BASE = PREVIOUS.BASE
STAGE = (
    "gridcrew.server.m3.adr017.file-approval-withdrawal.v1",
    "file_approval_withdrawal",
    "fe79d496-6274-5ae3-939b-ed3bb8dd3b39",
)
PRIMARY, STANDBY, USE, ACCESS = BASE.identities(STAGE[0])
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(*STAGE[:2]) + "\n$$;")
ORIGINAL = BASE.EVALUATION_BASIS.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
PAIR = "AND ((a.id=s.primary_id"
CASE = "c.case_id='file_verify-N02'"
# The ordinary policy reserves both quote pins. Its existing send trigger rejects a standby send.
SCOPED = ORIGINAL.replace(
    PAIR,
    f"""AND ((r.id='{STAGE[2]}')=(s.source='{STAGE[0]}'))
          AND (r.id!='{STAGE[2]}' OR (c.round_number=1 AND c.case_id='file_verify-S09'))
          {PAIR}""",
).replace(
    CASE, f"c.case_id=CASE WHEN r.id='{STAGE[2]}' THEN 'file_verify-S09' ELSE 'file_verify-N02' END"
)
LOOKUP = "    SELECT * INTO slot FROM gridcrew_m3_first_business_slots()"
SEND = BASE.SEND.replace(
    LOOKUP,
    f"""
    IF EXISTS (
        SELECT 1 FROM model_calls m JOIN activity_operations o USING (tenant_id,operation_id)
        JOIN evaluation_case_tasks c ON (c.tenant_id,c.task_id)=(o.tenant_id,o.task_id)
        WHERE (m.tenant_id,m.id)=(NEW.tenant_id,NEW.call_id) AND c.run_id='{STAGE[2]}'
          AND (c.round_number!=1 OR c.case_id!='file_verify-S09'
            OR pin_id IS DISTINCT FROM '{PRIMARY}')
    ) THEN RAISE EXCEPTION 'withdrawal qualification permits one primary S09 only'
        USING ERRCODE='23514';
    END IF;
{LOOKUP}""",
)


def upgrade() -> None:
    assert SLOTS != PREVIOUS.SLOTS and ORIGINAL.count(PAIR) == ORIGINAL.count(CASE) == 1
    assert BASE.SEND.count(LOOKUP) == 1
    opening = PREVIOUS.PREVIOUS.PREVIOUS.opening(STAGE, PREVIOUS.STAGE)
    BASE.DDL._execute(f"""
        {SLOTS}
        {SCOPED}
        {SEND}
        {opening}
        CREATE TRIGGER trg_m3_withdrawal_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ('{PRIMARY}','{STANDBY}','{USE}','{ACCESS}'))
        EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence
            WHERE id IN ('{PRIMARY}','{STANDBY}','{USE}','{ACCESS}'))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{STAGE[2]}') THEN
            RAISE EXCEPTION 'preserve the withdrawal Run and its first use' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_withdrawal_immutable ON evidence;
        DROP TRIGGER trg_m3_file_approval_withdrawal ON evidence;
        {ORIGINAL}
        {BASE.SEND}
        {PREVIOUS.SLOTS}
    """)
