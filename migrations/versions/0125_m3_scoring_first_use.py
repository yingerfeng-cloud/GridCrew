"""Confirm one new Worker on the authorized N02 using the previous scored employee's receipt."""

# ruff: noqa: E501, S608 -- migration constants identify immutable approvals and their SQL objects.
from importlib import import_module

revision = "0125_m3_scoring_first_use"
down_revision = "0124_m3_first_use_lock"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0123_m3_zero_send_replacement")
BASE = PREVIOUS.BASE
SOURCE = "gridcrew.server.m3.adr017.file-scoring.v1"
RUN = "64713454-7bb5-5f3c-8176-fd38193c7b5d"
PRIMARY, STANDBY, USE, ACCESS = BASE.identities(SOURCE)
IDS = ", ".join(f"'{value}'" for value in (PRIMARY, STANDBY, USE, ACCESS))
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(SOURCE, "file_scoring") + "\n$$;")

GUARD = f"""
CREATE FUNCTION gridcrew_m3_file_scoring_opening() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE decision jsonb := NEW.verification_details->'approval';
        parent_id uuid := CASE WHEN NEW.id='{PRIMARY}' THEN '{PREVIOUS.PRIMARY}'::uuid ELSE '{PREVIOUS.STANDBY}'::uuid END;
        varying_fields text[] := ARRAY['slot','run_id','suite_version','suite_checksum','observed_at','expires_at'];
BEGIN
    IF NEW.request_id IS DISTINCT FROM '{RUN}' OR NEW.source IS DISTINCT FROM '{SOURCE}'
       OR (NEW.schema_version,NEW.verification_status,NEW.source_kind)
          IS DISTINCT FROM (1,'verified','model_first_business_authorization_v1')
       OR (decision->>'run_id',decision->>'slot') IS DISTINCT FROM ('{RUN}','file_scoring')
       OR NOT EXISTS (
          SELECT 1 FROM evidence prior
          JOIN evidence original ON original.id='{PREVIOUS.PRIMARY}' AND original.tenant_id=prior.tenant_id
          JOIN evidence receipt ON receipt.id='{PREVIOUS.ACCESS_ID}' AND receipt.tenant_id=prior.tenant_id
          JOIN suite_versions a ON a.tenant_id=prior.tenant_id AND a.suite_id=(decision->>'suite_id')::uuid
              AND a.checksum=prior.verification_details->'approval'->>'suite_checksum'
          JOIN suite_versions b ON (b.tenant_id,b.suite_id)=(a.tenant_id,a.suite_id)
              AND b.version=(decision->>'suite_version')::int AND b.checksum=decision->>'suite_checksum'
          WHERE prior.id=parent_id AND prior.request_id='{PREVIOUS.NEW_RUN}' AND prior.source='{PREVIOUS.SOURCE}'
            AND prior.source_kind=NEW.source_kind AND prior.verification_status='verified'
            AND (prior.tenant_id,prior.organization_id,prior.workspace_id,prior.actor_id,prior.service_or_model_version)
                =(NEW.tenant_id,NEW.organization_id,NEW.workspace_id,NEW.actor_id,NEW.service_or_model_version)
            AND ((prior.verification_details->'approval') - varying_fields)=(decision - varying_fields)
            AND ((prior.verification_details->'target') - 'credential_binding_id')=((NEW.verification_details->'target') - 'credential_binding_id')
            AND (a.snapshot - 'version' #- '{{rules,observer_code}}')=(b.snapshot - 'version' #- '{{rules,observer_code}}')
            AND receipt.source_kind='model_account_access_v1' AND receipt.verification_status='verified'
            AND (receipt.organization_id,receipt.workspace_id)=(prior.organization_id,prior.workspace_id)
            AND receipt.verification_details->'target'=original.verification_details->'target'
            AND (receipt.verification_details->>'expires_at')::timestamptz > now()
       ) OR NOT (
          SELECT count(*)=2 AND count(*) FILTER (WHERE c.round_number=1 AND c.case_id='file_verify-N02'
              AND w.close_status='completed' AND w.closed_at IS NOT NULL)=1
            AND count(*) FILTER (WHERE c.round_number=2 AND c.case_id='file_verify-S09'
              AND w.close_status='cancelled' AND w.closed_at IS NOT NULL)=1
          FROM evaluation_case_tasks c JOIN workflow_execution_runs w USING (tenant_id,task_id)
          WHERE c.tenant_id=NEW.tenant_id AND c.run_id='{PREVIOUS.NEW_RUN}'
       ) THEN
        RAISE EXCEPTION 'scoring opening needs the verified predecessor receipt, closed cases and matching suite' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_m3_file_scoring_opening BEFORE INSERT ON evidence FOR EACH ROW
WHEN (NEW.id IN ('{PRIMARY}','{STANDBY}')) EXECUTE FUNCTION gridcrew_m3_file_scoring_opening();
CREATE TRIGGER trg_m3_file_scoring_immutable BEFORE UPDATE OR DELETE ON evidence FOR EACH ROW
WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
"""


def upgrade() -> None:
    assert SLOTS != PREVIOUS.SLOTS
    BASE.DDL._execute(SLOTS + GUARD)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS})) THEN
            RAISE EXCEPTION 'recorded file scoring opening prevents downgrade' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_file_scoring_immutable ON evidence;
        DROP TRIGGER trg_m3_file_scoring_opening ON evidence;
        DROP FUNCTION gridcrew_m3_file_scoring_opening();
    """)
    BASE.DDL._execute(PREVIOUS.SLOTS)
