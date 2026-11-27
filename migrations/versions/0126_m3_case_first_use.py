"""Bind the approved one-case checkpoint to the same employee and evaluation rules."""

# ruff: noqa: E501, S608 -- fixed migration inputs only.
from importlib import import_module

revision = "0126_m3_case_first_use"
down_revision = "0125_m3_scoring_first_use"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0125_m3_scoring_first_use")
BASE = PREVIOUS.BASE
RUN = "196d8561-2aef-54ce-93b9-1bf42515e109"
SLOT = "file_case_checkpoint"
SOURCE = "gridcrew.server.m3.adr016.file-case.v1"
PRIMARY, STANDBY, USE, ACCESS = BASE.identities(SOURCE)
IDS = ", ".join(f"'{value}'" for value in (PRIMARY, STANDBY, USE, ACCESS))
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(SOURCE, SLOT) + "\n$$;")


# Only implementation fingerprints and the version counter move. Compare every other
# snapshot field, including inputs, policies, thresholds and expected business decisions.
def suite_contents(alias: str) -> str:
    return (
        f"({alias}.snapshot - 'version' #- '{{rules,observer_code}}' "
        "#- '{rules,scoring_code_checksum}' #- '{rules,privacy_witness_verifier_checksum}')"
    )


GUARD = f"""
CREATE FUNCTION gridcrew_m3_case_checkpoint_opening() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE decision jsonb := NEW.verification_details->'approval';
        parent_id uuid := CASE WHEN NEW.id='{PRIMARY}' THEN '{PREVIOUS.PRIMARY}'::uuid ELSE '{PREVIOUS.STANDBY}'::uuid END;
        changed text[] := ARRAY['slot','run_id','suite_version','suite_checksum','observed_at','expires_at'];
BEGIN
    IF (NEW.source,NEW.request_id,NEW.schema_version,NEW.verification_status,NEW.source_kind,
        decision->>'slot',decision->>'run_id') IS DISTINCT FROM
       ('{SOURCE}','{RUN}',1,'verified','model_first_business_authorization_v1','{SLOT}','{RUN}')
       OR NOT EXISTS (
        SELECT 1 FROM evidence prior
        JOIN evidence original ON original.id='{PREVIOUS.PRIMARY}' AND original.tenant_id=prior.tenant_id
        JOIN evidence receipt ON receipt.id='{PREVIOUS.ACCESS}' AND receipt.tenant_id=prior.tenant_id
        JOIN suite_versions prior_suite ON prior_suite.tenant_id=prior.tenant_id AND prior_suite.suite_id=(decision->>'suite_id')::uuid
            AND prior_suite.checksum=prior.verification_details->'approval'->>'suite_checksum'
        JOIN suite_versions new_suite ON (new_suite.tenant_id,new_suite.suite_id)=(prior_suite.tenant_id,prior_suite.suite_id)
            AND new_suite.version=(decision->>'suite_version')::int AND new_suite.checksum=decision->>'suite_checksum'
        WHERE prior.id=parent_id AND prior.source='{PREVIOUS.SOURCE}' AND prior.request_id='{PREVIOUS.RUN}'
            AND prior.source_kind=NEW.source_kind AND prior.verification_status='verified'
            AND (prior.tenant_id,prior.organization_id,prior.workspace_id,prior.actor_id,prior.service_or_model_version)
                =(NEW.tenant_id,NEW.organization_id,NEW.workspace_id,NEW.actor_id,NEW.service_or_model_version)
            AND ((prior.verification_details->'approval') - changed)=(decision - changed)
            AND ((prior.verification_details->'target') - 'credential_binding_id')
                =((NEW.verification_details->'target') - 'credential_binding_id')
            AND {suite_contents("prior_suite")}={suite_contents("new_suite")}
            AND receipt.source_kind='model_account_access_v1' AND receipt.verification_status='verified'
            AND (receipt.organization_id,receipt.workspace_id)=(prior.organization_id,prior.workspace_id)
            AND receipt.verification_details->'target'=original.verification_details->'target'
            AND EXISTS (SELECT 1 FROM evaluation_case_tasks c JOIN workflow_execution_runs w USING (tenant_id,task_id)
                WHERE c.tenant_id=prior.tenant_id AND c.run_id='{PREVIOUS.RUN}'
                AND c.round_number=1 AND c.case_id='file_verify-N02' AND w.close_status='completed' AND w.closed_at IS NOT NULL)
       ) THEN RAISE EXCEPTION 'case checkpoint requires the verified predecessor, same rules and closed N02'
           USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_m3_case_checkpoint_opening BEFORE INSERT ON evidence FOR EACH ROW
WHEN (NEW.id IN ('{PRIMARY}','{STANDBY}')) EXECUTE FUNCTION gridcrew_m3_case_checkpoint_opening();
CREATE TRIGGER trg_m3_case_checkpoint_immutable BEFORE UPDATE OR DELETE ON evidence FOR EACH ROW
WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
"""


def upgrade() -> None:
    assert SLOTS != PREVIOUS.SLOTS
    BASE.DDL._execute(SLOTS + GUARD)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS})) THEN
            RAISE EXCEPTION 'recorded case checkpoint prevents downgrade' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_case_checkpoint_immutable ON evidence;
        DROP TRIGGER trg_m3_case_checkpoint_opening ON evidence;
        DROP FUNCTION gridcrew_m3_case_checkpoint_opening();
    """)
    BASE.DDL._execute(PREVIOUS.SLOTS)
