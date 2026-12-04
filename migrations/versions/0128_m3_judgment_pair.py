"""Admit the approved v58 pilot and the subsequent same-run qualification."""

# ruff: noqa: E501, S608 -- immutable deployment decisions, never request inputs.
from importlib import import_module

revision = "0128_m3_judgment_pair"
down_revision = "0127_m3_zero_dispatch_checkpoint"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0127_m3_zero_dispatch_checkpoint")
BASE = PREVIOUS.BASE
PILOT = (
    "gridcrew.server.m3.adr016.judgment-pilot.v1",
    "file_judgment_pilot",
    "6d93bf36-1524-51ec-aee0-653d55abd1b3",
)
FULL = (
    "gridcrew.server.m3.adr016.judgment-run.v1",
    "file_judgment_run",
    "fa65190d-b9bd-54ff-80b4-ec7bca688c6b",
)
STAGES = (PILOT, FULL)
SLOTS = PREVIOUS.SLOTS.replace(
    "\n$$;",
    ", " + ", ".join(BASE.slot_values(source, slot) for source, slot, _ in STAGES) + "\n$$;",
)
IDS = ", ".join(f"'{v}'" for source, _, _ in STAGES for v in BASE.identities(source))

GUARD = f"""
CREATE FUNCTION gridcrew_m3_judgment_opening() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE decision jsonb := NEW.verification_details->'approval';
        changed text[] := ARRAY['slot','run_id','suite_version','suite_checksum','observed_at','expires_at'];
BEGIN
    IF (NEW.source,NEW.request_id,NEW.schema_version,NEW.verification_status,NEW.source_kind,
        decision->>'slot',decision->>'run_id') IS DISTINCT FROM
       (TG_ARGV[0],TG_ARGV[2],1,'verified','model_first_business_authorization_v1',TG_ARGV[1],TG_ARGV[2])
       OR NOT EXISTS (
        SELECT 1 FROM gridcrew_m3_first_business_slots() s
        JOIN evidence p ON p.id=CASE WHEN NEW.id=TG_ARGV[5]::uuid THEN s.primary_id ELSE s.standby_id END
        JOIN evidence primary_basis ON primary_basis.id=s.primary_id AND primary_basis.tenant_id=p.tenant_id
        JOIN evidence receipt ON receipt.id=s.access_id AND receipt.tenant_id=p.tenant_id
        JOIN suite_versions a ON a.tenant_id=p.tenant_id AND a.suite_id=(decision->>'suite_id')::uuid
            AND a.checksum=p.verification_details->'approval'->>'suite_checksum'
        JOIN suite_versions b ON (b.tenant_id,b.suite_id)=(a.tenant_id,a.suite_id)
            AND b.version=(decision->>'suite_version')::int AND b.checksum=decision->>'suite_checksum'
        JOIN evaluation_case_tasks c ON c.tenant_id=p.tenant_id AND c.run_id=TG_ARGV[4]::uuid
            AND c.round_number=1 AND c.case_id='file_verify-N02'
        JOIN workflow_execution_runs w ON (w.tenant_id,w.task_id)=(c.tenant_id,c.task_id)
            AND w.close_status='completed' AND w.closed_at IS NOT NULL
        WHERE s.source=TG_ARGV[3] AND p.source=s.source AND p.request_id=TG_ARGV[4]
            AND (p.tenant_id,p.organization_id,p.workspace_id,p.actor_id,p.service_or_model_version,p.source_kind,p.verification_status)
                =(NEW.tenant_id,NEW.organization_id,NEW.workspace_id,NEW.actor_id,NEW.service_or_model_version,NEW.source_kind,'verified')
            AND ((p.verification_details->'approval') - changed)=(decision - changed)
            AND ((p.verification_details->'target') - 'credential_binding_id')=((NEW.verification_details->'target') - 'credential_binding_id')
            AND {PREVIOUS.PREVIOUS.suite_contents("a")}={PREVIOUS.PREVIOUS.suite_contents("b")}
            AND receipt.source_kind='model_account_access_v1' AND receipt.verification_status='verified'
            AND (receipt.organization_id,receipt.workspace_id)=(p.organization_id,p.workspace_id)
            AND receipt.verification_details->'target'=primary_basis.verification_details->'target'
            AND (TG_ARGV[1]!='file_judgment_run' OR EXISTS (
                SELECT 1 FROM evidence journal JOIN evaluation_runs r ON r.tenant_id=p.tenant_id AND r.id=c.run_id
                WHERE (journal.tenant_id,journal.organization_id,journal.workspace_id,journal.actor_id)=
                    (p.tenant_id,p.organization_id,p.workspace_id,p.actor_id)
                    AND journal.source_kind='evaluation_journal_closing_v1' AND journal.verification_status='verified'
                    AND journal.verification_details->'receipt'->>'run_id'=r.id::text
                    AND journal.verification_details->'receipt'->>'run_checksum'=r.checksum
            ))
       ) THEN RAISE EXCEPTION 'judgment opening lacks its verified predecessor or unchanged suite'
           USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
"""


def upgrade() -> None:
    assert SLOTS != PREVIOUS.SLOTS
    statements = [SLOTS, GUARD]
    previous_source, previous_run = PREVIOUS.SOURCE, PREVIOUS.RUN
    for source, slot, run in STAGES:
        primary, standby, _, _ = BASE.identities(source)
        statements.append(f"""
            CREATE TRIGGER trg_m3_{slot} BEFORE INSERT ON evidence FOR EACH ROW
            WHEN (NEW.id IN ('{primary}','{standby}')) EXECUTE FUNCTION gridcrew_m3_judgment_opening(
                '{source}','{slot}','{run}','{previous_source}','{previous_run}','{primary}');
        """)
        previous_source, previous_run = source, run
    statements.append(f"""
        CREATE TRIGGER trg_m3_judgment_pair_immutable BEFORE UPDATE OR DELETE ON evidence FOR EACH ROW
        WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)
    BASE.DDL._execute("\n".join(statements))


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS})) THEN
            RAISE EXCEPTION 'recorded judgment opening prevents downgrade' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_judgment_pair_immutable ON evidence;
        DROP TRIGGER trg_m3_file_judgment_run ON evidence;
        DROP TRIGGER trg_m3_file_judgment_pilot ON evidence;
        DROP FUNCTION gridcrew_m3_judgment_opening();
    """)
    BASE.DDL._execute(PREVIOUS.SLOTS)
