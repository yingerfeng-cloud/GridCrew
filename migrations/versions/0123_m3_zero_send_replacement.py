"""Preserve both v58 authorizations and allow at most one original first send."""

# ruff: noqa: E501, S608 -- SQL contains only fixed migration constants.
from importlib import import_module

revision = "0123_m3_zero_send_replacement"
down_revision = "0122_m3_formal_first_business"
branch_labels = None
depends_on = None

FORMAL = import_module("migrations.versions.0122_m3_formal_first_business")
BASE = FORMAL.BASE
OLD_SOURCE = "gridcrew.server.m3.adr017.file-evaluation.v1"
SOURCE = "gridcrew.server.m3.adr017.file-evaluation.replacement.v1"
OLD_RUN = "0eb7ebfb-cead-5e3e-8c1d-f986552ad65f"
NEW_RUN = "4ffef1b8-2f27-5e81-8b03-bec131450e46"
OLD_TASK = "1dc2fe97-bb35-58ab-9148-c9cc3884edaf"
OLD_NATIVE = "01a1e8f0-d1b9-7e7e-9e14-763a5f20a655"
OLD_PRIMARY, OLD_STANDBY, USE_ID, ACCESS_ID = BASE.identities(OLD_SOURCE)
PRIMARY, STANDBY, _, _ = BASE.identities(SOURCE)
ALIAS = f"('{SOURCE}', 'file_evaluation_replacement', '{PRIMARY}'::uuid, '{STANDBY}'::uuid, '{USE_ID}'::uuid, '{ACCESS_ID}'::uuid)"
SLOTS = FORMAL.FORMAL_SLOTS.replace("\n$$;", ", " + ALIAS + "\n$$;")

# The same original row serializes claiming the old use and binding its successor.
# Only the observer and Suite version may have changed in the frozen evaluation.
GUARD = f"""
CREATE FUNCTION gridcrew_m3_zero_send_replacement() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE decision jsonb := NEW.verification_details->'approval'; previous_id uuid;
BEGIN
    PERFORM 1 FROM evidence WHERE id='{OLD_PRIMARY}' FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'original file first-use authorization is missing' USING ERRCODE='23514'; END IF;
    IF NEW.id='{USE_ID}' THEN
        IF EXISTS (SELECT 1 FROM evidence WHERE id='{PRIMARY}')
           AND (NEW.source,NEW.verification_details->>'approval_id') IS DISTINCT FROM ('{SOURCE}','{PRIMARY}') THEN
            RAISE EXCEPTION 'superseded file evaluation cannot consume first use' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    previous_id := CASE WHEN NEW.id='{PRIMARY}' THEN '{OLD_PRIMARY}'::uuid ELSE '{OLD_STANDBY}'::uuid END;
    IF NEW.source IS DISTINCT FROM '{SOURCE}' OR NEW.request_id IS DISTINCT FROM '{NEW_RUN}'
       OR NEW.source_kind IS DISTINCT FROM 'model_first_business_authorization_v1'
       OR (NEW.schema_version,NEW.verification_status) IS DISTINCT FROM (1,'verified')
       OR decision->>'slot' IS DISTINCT FROM 'file_evaluation_replacement'
       OR decision->>'run_id' IS DISTINCT FROM '{NEW_RUN}'
       OR EXISTS (SELECT 1 FROM evidence WHERE id IN ('{USE_ID}','{ACCESS_ID}'))
       OR NOT EXISTS (
          SELECT 1 FROM evidence a
          JOIN suite_versions old_suite ON old_suite.tenant_id=a.tenant_id
            AND old_suite.suite_id=(a.verification_details->'approval'->>'suite_id')::uuid
            AND old_suite.checksum=a.verification_details->'approval'->>'suite_checksum'
          JOIN suite_versions new_suite ON (new_suite.tenant_id,new_suite.suite_id)=(old_suite.tenant_id,old_suite.suite_id)
            AND new_suite.version=(decision->>'suite_version')::int AND new_suite.checksum=decision->>'suite_checksum'
          WHERE a.id=previous_id AND a.source='{OLD_SOURCE}' AND a.request_id='{OLD_RUN}'
            AND a.source_kind=NEW.source_kind AND a.verification_status='verified' AND a.schema_version=1
            AND (a.tenant_id,a.organization_id,a.workspace_id,a.actor_id,a.service_or_model_version)=
                (NEW.tenant_id,NEW.organization_id,NEW.workspace_id,NEW.actor_id,NEW.service_or_model_version)
            AND (old_suite.snapshot - 'version' #- '{{rules,observer_code}}')=(new_suite.snapshot - 'version' #- '{{rules,observer_code}}')
            AND ((a.verification_details->'approval') - ARRAY['slot','run_id','suite_version','suite_checksum','observed_at','expires_at'])
                =(decision - ARRAY['slot','run_id','suite_version','suite_checksum','observed_at','expires_at'])
            AND ((a.verification_details->'target') - 'credential_binding_id')=((NEW.verification_details->'target') - 'credential_binding_id')
       ) OR NOT EXISTS (
          SELECT 1 FROM evaluation_case_tasks c JOIN workflow_execution_runs w USING (tenant_id,task_id)
          WHERE c.tenant_id=NEW.tenant_id AND c.run_id='{OLD_RUN}' AND c.task_id='{OLD_TASK}'
            AND c.round_number=1 AND c.case_id='file_verify-N02' AND w.run_generation=1
            AND w.run_id='{OLD_NATIVE}' AND w.close_status='failed' AND w.close_event_id=31 AND w.closed_at IS NOT NULL
       ) OR EXISTS (
          SELECT 1 FROM evaluation_case_tasks c JOIN workflow_execution_runs w USING (tenant_id,task_id)
          WHERE c.tenant_id=NEW.tenant_id AND c.run_id='{OLD_RUN}' AND w.run_id<>'{OLD_NATIVE}'
       ) OR EXISTS (
          SELECT 1 FROM evaluation_case_tasks c JOIN activity_operations o USING (tenant_id,task_id)
          JOIN model_calls m USING (tenant_id,operation_id) WHERE c.tenant_id=NEW.tenant_id AND c.run_id='{OLD_RUN}'
       ) THEN
        RAISE EXCEPTION 'replacement needs identical scope and rules, closed original N02 and zero model calls' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_m3_zero_send_replacement BEFORE INSERT ON evidence
FOR EACH ROW WHEN (NEW.id IN ('{PRIMARY}','{STANDBY}','{USE_ID}')) EXECUTE FUNCTION gridcrew_m3_zero_send_replacement();
CREATE TRIGGER trg_m3_zero_send_proof_immutable BEFORE UPDATE OR DELETE ON evidence
FOR EACH ROW WHEN (OLD.id IN ('{PRIMARY}','{STANDBY}')) EXECUTE FUNCTION gridcrew_first_business_immutable();
"""


def upgrade() -> None:
    assert SLOTS != FORMAL.FORMAL_SLOTS
    BASE.DDL._execute(SLOTS + GUARD)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ('{PRIMARY}','{STANDBY}')) THEN
            RAISE EXCEPTION 'zero-send replacement history prevents downgrade' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_zero_send_proof_immutable ON evidence;
        DROP TRIGGER trg_m3_zero_send_replacement ON evidence;
        DROP FUNCTION gridcrew_m3_zero_send_replacement();
    """)
    BASE.DDL._execute(FORMAL.FORMAL_SLOTS)
