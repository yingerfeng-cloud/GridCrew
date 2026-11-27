"""Transfer the unused checkpoint send to the one approved zero-dispatch replacement."""

# ruff: noqa: E501, S608 -- fixed migration SQL, with no external parameters.
from importlib import import_module

revision = "0127_m3_zero_dispatch_checkpoint"
down_revision = "0126_m3_case_first_use"
branch_labels = None
depends_on = None
PREVIOUS = import_module("migrations.versions.0126_m3_case_first_use")
BASE = PREVIOUS.BASE
RUN = "bdf2bb5d-4b9f-507a-8de3-fb5a5b419dbc"
SOURCE = "gridcrew.server.m3.adr016.file-case.retry.v1"
SLOT = "file_case_checkpoint_retry"
PRIMARY, STANDBY, _, _ = BASE.identities(SOURCE)
ALIAS = f"('{SOURCE}', '{SLOT}', '{PRIMARY}'::uuid, '{STANDBY}'::uuid, '{PREVIOUS.USE}'::uuid, '{PREVIOUS.ACCESS}'::uuid)"
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + ALIAS + "\n$$;")

GUARD = f"""
CREATE FUNCTION gridcrew_m3_zero_dispatch_checkpoint() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE decision jsonb := NEW.verification_details->'approval';
        original uuid := CASE WHEN NEW.id='{PRIMARY}' THEN '{PREVIOUS.PRIMARY}'::uuid ELSE '{PREVIOUS.STANDBY}'::uuid END;
        changed text[] := ARRAY['slot','run_id','suite_version','suite_checksum','observed_at','expires_at'];
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('m3-first-use:{PREVIOUS.PRIMARY}',0));
    IF NEW.id='{PREVIOUS.USE}' THEN
        IF EXISTS (SELECT 1 FROM evidence WHERE id='{PRIMARY}') AND
            (NEW.source,NEW.verification_details->>'approval_id') IS DISTINCT FROM ('{SOURCE}','{PRIMARY}')
        THEN RAISE EXCEPTION 'superseded checkpoint cannot consume the first send' USING ERRCODE='23514'; END IF;
        RETURN NEW;
    END IF;
    IF (NEW.source,NEW.request_id,NEW.schema_version,NEW.verification_status,NEW.source_kind,decision->>'slot',decision->>'run_id')
        IS DISTINCT FROM ('{SOURCE}','{RUN}',1,'verified','model_first_business_authorization_v1','{SLOT}','{RUN}')
        OR EXISTS (SELECT 1 FROM evidence WHERE id IN ('{PREVIOUS.USE}','{PREVIOUS.ACCESS}'))
        OR NOT EXISTS (
            SELECT 1 FROM evidence p JOIN suite_versions a ON a.tenant_id=p.tenant_id
                AND a.suite_id=(decision->>'suite_id')::uuid AND a.checksum=p.verification_details->'approval'->>'suite_checksum'
            JOIN suite_versions b ON (b.tenant_id,b.suite_id)=(a.tenant_id,a.suite_id)
                AND b.version=(decision->>'suite_version')::int AND b.checksum=decision->>'suite_checksum'
            WHERE p.id=original AND p.source='{PREVIOUS.SOURCE}' AND p.request_id='{PREVIOUS.RUN}'
                AND (p.tenant_id,p.organization_id,p.workspace_id,p.actor_id,p.service_or_model_version,p.source_kind,p.verification_status)
                    =(NEW.tenant_id,NEW.organization_id,NEW.workspace_id,NEW.actor_id,NEW.service_or_model_version,NEW.source_kind,'verified')
                AND ((p.verification_details->'approval') - changed)=(decision - changed)
                AND ((p.verification_details->'target') - 'credential_binding_id')=((NEW.verification_details->'target') - 'credential_binding_id')
                AND {PREVIOUS.suite_contents("a")}={PREVIOUS.suite_contents("b")}
        ) OR NOT (
            SELECT count(*)=180 AND count(d.id)=180 AND count(DISTINCT c.task_id)=180
                AND bool_and(d.status='pending') AND count(w.task_id)=0 AND count(o.task_id)=0
            FROM evaluation_case_tasks c LEFT JOIN temporal_dispatch_records d ON d.tenant_id=c.tenant_id
                AND d.target_id=c.task_id AND d.kind='start'
            LEFT JOIN workflow_execution_chains w ON w.tenant_id=c.tenant_id AND w.task_id=c.task_id
            LEFT JOIN activity_operations o ON o.tenant_id=c.tenant_id AND o.task_id=c.task_id
            WHERE c.tenant_id=NEW.tenant_id AND c.run_id='{PREVIOUS.RUN}'
        ) THEN RAISE EXCEPTION 'checkpoint replacement requires 180 pending originals, zero executions and the same rules'
            USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_m3_zero_dispatch_checkpoint BEFORE INSERT ON evidence FOR EACH ROW
WHEN (NEW.id IN ('{PRIMARY}','{STANDBY}','{PREVIOUS.USE}')) EXECUTE FUNCTION gridcrew_m3_zero_dispatch_checkpoint();
CREATE TRIGGER trg_m3_zero_dispatch_checkpoint_immutable BEFORE UPDATE OR DELETE ON evidence FOR EACH ROW
WHEN (OLD.id IN ('{PRIMARY}','{STANDBY}')) EXECUTE FUNCTION gridcrew_first_business_immutable();
"""


def upgrade() -> None:
    assert SLOTS != PREVIOUS.SLOTS
    BASE.DDL._execute(SLOTS + GUARD)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ('{PRIMARY}','{STANDBY}')) THEN
            RAISE EXCEPTION 'recorded zero-dispatch replacement prevents downgrade' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_zero_dispatch_checkpoint_immutable ON evidence;
        DROP TRIGGER trg_m3_zero_dispatch_checkpoint ON evidence;
        DROP FUNCTION gridcrew_m3_zero_dispatch_checkpoint();
    """)
    BASE.DDL._execute(PREVIOUS.SLOTS)
