"""Bind the single formal ADR-017 opening to its original business Task."""

# ruff: noqa: E501, S608 -- Migration text contains only fixed schema names and deployment constants.

from importlib import import_module

revision = "0122_m3_formal_first_business"
down_revision = "0121_m3_scoped_first_business"
branch_labels = None
depends_on = None

BASE = import_module("migrations.versions.0121_m3_scoped_first_business")
SOURCE = "gridcrew.server.m3.adr017.file-formal.v1"
PRIMARY_ID, STANDBY_ID, USE_ID, ACCESS_ID = BASE.identities(SOURCE)
IDS = ", ".join(f"'{v}'" for v in (PRIMARY_ID, STANDBY_ID, USE_ID, ACCESS_ID))
SLOTS = BASE.SLOTS.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")
FORMAL_SLOTS = SLOTS.replace("\n$$;", ", " + BASE.slot_values(SOURCE, "file_formal") + "\n$$;")
assert FORMAL_SLOTS != SLOTS

FORMAL = f"""
CREATE FUNCTION gridcrew_m3_formal_first_basis(
    p_tenant uuid, p_task uuid, p_release uuid, p_access uuid, p_target text)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1 FROM formal_task_bindings b
        JOIN evidence a ON a.id=p_access AND a.tenant_id=b.tenant_id
        JOIN formal_task_bindings f ON f.tenant_id=b.tenant_id AND f.task_id::text=a.request_id
        JOIN tasks first_task ON (first_task.tenant_id,first_task.id)=(f.tenant_id,f.task_id)
        JOIN employee_release_publications pub ON (pub.tenant_id,pub.employee_id,pub.release_id)=(f.tenant_id,f.employee_id,f.release_id)
        JOIN employee_activation_events ev ON (ev.tenant_id,ev.employee_id,ev.workspace_id,ev.revision)=
            (f.tenant_id,f.employee_id,f.workspace_id,f.activation_revision)
        CROSS JOIN LATERAL (SELECT a.verification_details->'approval' AS d) decision
        WHERE (b.tenant_id,b.task_id,b.release_id)=(p_tenant,p_task,p_release)
          AND (b.employee_id,b.workspace_id)=(f.employee_id,f.workspace_id)
          AND b.document->>'execution_principal_id'=f.document->>'execution_principal_id'
          AND b.document->'scope'=f.document->'scope' AND f.workspace_id=a.workspace_id
          AND first_task.organization_id=a.organization_id AND first_task.workspace_id=a.workspace_id
          AND pub.id::text=f.document->>'publication_id' AND pub.candidate_checksum=d->>'candidate_checksum'
          AND ev.id::text=f.document->>'activation_event_id' AND ev.operation_id::text=f.document->>'activation_operation_id'
          AND ev.release_id=f.release_id AND ev.action IN ('activate','rollout','rollback')
          AND a.source='{SOURCE}' AND a.source_kind='model_first_business_authorization_v1'
          AND a.schema_version=1 AND a.verification_status='verified'
          AND a.verification_details->>'profile'='gridcrew.m3.first-business-basis.v1'
          AND a.verification_details->'target'->>'provider_profile'='openai_global_chat_v1'
          AND a.verification_details->'target'->>'target_key'=p_target
          AND d->>'slot'='file_formal' AND d->>'task_id'=f.task_id::text
          AND d->>'employee_id'=f.employee_id::text AND d->>'release_id'=f.release_id::text
          AND d->>'executor_id'=a.actor_id::text AND d->>'executor_id'=f.document->>'execution_principal_id'
          AND d->>'requester_id'=first_task.requester_principal_id::text AND d->'scope'=f.document->'scope'
          AND d->>'binding_checksum'=f.checksum AND d->>'input_digest'=f.document->>'input_digest'
          AND d->'goal_input'=f.document->'request'->'goal_input'
          AND jsonb_build_array(d->'source_input')=f.document->'request'->'sources'
          AND NOT EXISTS (SELECT 1 FROM formal_schedule_occurrence_sources o WHERE (o.tenant_id,o.task_id)=(f.tenant_id,f.task_id))
          AND (
              (p_access='{PRIMARY_ID}' AND p_target='{BASE.PRIMARY}' AND b.task_id=f.task_id)
              OR (p_access='{STANDBY_ID}' AND p_target='{BASE.STANDBY}' AND
                  (b.task_id=f.task_id OR EXISTS (SELECT 1 FROM evidence acc
                      WHERE (acc.id,acc.tenant_id,acc.organization_id,acc.workspace_id)=
                          ('{ACCESS_ID}'::uuid,a.tenant_id,a.organization_id,a.workspace_id)
                        AND acc.source_kind='model_account_access_v1' AND acc.verification_status='verified')))
          )
    )
$$;
"""
OLD_GATE = "gridcrew_m3_evaluation_first_basis(\n                        NEW.tenant_id, NEW.task_id, NEW.target_id, a.id, pin->'target'->>'target_key')"
ARGS = "NEW.tenant_id, NEW.task_id, NEW.target_id, a.id, pin->'target'->>'target_key'"
NEW_GATE = f"(CASE WHEN a.source='{SOURCE}' THEN gridcrew_m3_formal_first_basis({ARGS}) ELSE {OLD_GATE} END)"
assert BASE.NEW.count(OLD_GATE) == 1
NEW = BASE.NEW.replace(OLD_GATE, NEW_GATE)


def upgrade() -> None:
    BASE.DDL._execute(FORMAL_SLOTS + FORMAL)
    BASE.DDL._execute(BASE.DDL.replacement_sql(BASE.PREVIOUS.FUNCTION, BASE.NEW, NEW))
    BASE.DDL._execute(f"""
        CREATE TRIGGER trg_formal_first_business_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS})) THEN
            RAISE EXCEPTION 'formal first use history prevents downgrade' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_formal_first_business_immutable ON evidence;
    """)
    BASE.DDL._execute(BASE.DDL.replacement_sql(BASE.PREVIOUS.FUNCTION, NEW, BASE.NEW))
    BASE.DDL._execute("DROP FUNCTION gridcrew_m3_formal_first_basis(uuid,uuid,uuid,uuid,text);")
    BASE.DDL._execute(SLOTS)
