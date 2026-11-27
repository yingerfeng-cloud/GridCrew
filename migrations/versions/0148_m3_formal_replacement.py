"""Allow the single approved substitute after the original V58 formal Task failed."""

# ruff: noqa: E501, S608 -- SQL uses fixed migration literals.
from importlib import import_module

revision = "0148_m3_formal_replacement"
down_revision = "0147_m3_v58_supplement_retry"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0147_m3_v58_supplement_retry")
ORIGINAL = import_module("migrations.versions.0122_m3_formal_first_business")
BASE = ORIGINAL.BASE
SOURCE = "gridcrew.server.m3.adr017.file-formal-replacement.v1"
SLOT = "file_formal_replacement"
ORIGINAL_TASK = "c6bfcd77-16c4-5104-9e07-87313a57f508"
ORIGINAL_RUN = "01a21d05-ef8a-7304-a7ed-7d00af1ee665"
BUSINESS_KEY = "m3-v58-file-first-replacement-20261127"
IDS = ", ".join(f"'{identity}'" for identity in BASE.identities(SOURCE))
SLOTS = PREVIOUS.SLOTS.replace("\n$$;", ", " + BASE.slot_values(SOURCE, SLOT) + "\n$$;")

ELIGIBLE = f"""
CREATE FUNCTION gridcrew_m3_formal_replacement_task(p_tenant uuid, p_task uuid)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1 FROM formal_task_bindings current_binding
        JOIN tasks current_task ON (current_task.tenant_id,current_task.id)=
            (current_binding.tenant_id,current_binding.task_id)
        JOIN formal_task_bindings original ON (original.tenant_id,original.task_id)=
            (current_binding.tenant_id,'{ORIGINAL_TASK}'::uuid)
        JOIN workflow_execution_runs native ON (native.tenant_id,native.task_id,native.run_id)=
            (original.tenant_id,original.task_id,'{ORIGINAL_RUN}')
        JOIN evidence basis ON basis.id='{ORIGINAL.PRIMARY_ID}' AND basis.tenant_id=original.tenant_id
        JOIN evidence used ON used.id='{ORIGINAL.USE_ID}' AND used.tenant_id=original.tenant_id
        WHERE (current_binding.tenant_id,current_binding.task_id)=(p_tenant,p_task)
          AND current_task.business_key='{BUSINESS_KEY}' AND current_task.id<>original.task_id
          AND native.run_generation=1 AND native.close_status='failed'
          AND native.close_event_id IS NOT NULL AND native.closed_at IS NOT NULL
          AND basis.source_kind='model_first_business_authorization_v1'
          AND basis.source='{ORIGINAL.SOURCE}' AND basis.verification_status='verified'
          AND basis.request_id=original.task_id::text
          AND used.source_kind='model_first_business_send_v1'
          AND used.source=basis.source AND used.verification_status='verified'
          AND used.verification_details->>'approval_id'=basis.id::text
          AND used.verification_details->>'task_id'=original.task_id::text
          AND (current_binding.employee_id,current_binding.workspace_id,current_binding.release_id,
               current_binding.activation_revision,current_binding.round_account_id)=
              (original.employee_id,original.workspace_id,original.release_id,
               original.activation_revision,original.round_account_id)
          AND current_binding.document->'scope'=original.document->'scope'
          AND current_binding.document->>'requested_by'=original.document->>'requested_by'
          AND current_binding.document->>'execution_principal_id'=original.document->>'execution_principal_id'
          AND current_binding.document->>'input_digest'=original.document->>'input_digest'
          AND (current_binding.document->'request') - 'business_key' - 'reason' =
              (original.document->'request') - 'business_key' - 'reason'
          AND NOT EXISTS (SELECT 1 FROM evidence acc WHERE acc.id='{ORIGINAL.ACCESS_ID}')
          AND NOT EXISTS (SELECT 1 FROM task_deliverables delivery
              WHERE (delivery.tenant_id,delivery.task_id)=(original.tenant_id,original.task_id))
    )
$$;
"""

FORMAL = (
    ORIGINAL.FORMAL.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    .replace(
        "        CROSS JOIN LATERAL",
        "        JOIN gridcrew_m3_first_business_slots() slot ON slot.source=a.source\n"
        "        CROSS JOIN LATERAL",
        1,
    )
    .replace(
        f"a.source='{ORIGINAL.SOURCE}'",
        f"a.source IN ('{ORIGINAL.SOURCE}','{SOURCE}')",
    )
    .replace("d->>'slot'='file_formal'", "d->>'slot'=slot.slot")
    .replace(f"p_access='{ORIGINAL.PRIMARY_ID}'", "p_access=slot.primary_id")
    .replace(f"p_access='{ORIGINAL.STANDBY_ID}'", "p_access=slot.standby_id")
    .replace(f"'{ORIGINAL.ACCESS_ID}'::uuid,a.tenant_id", "slot.access_id,a.tenant_id")
    .replace(
        "          AND NOT EXISTS (SELECT 1 FROM formal_schedule_occurrence_sources",
        f"          AND (a.source<>'{SOURCE}' OR gridcrew_m3_formal_replacement_task(f.tenant_id,f.task_id))\n"
        "          AND NOT EXISTS (SELECT 1 FROM formal_schedule_occurrence_sources",
        1,
    )
)
GRAPH = ORIGINAL.NEW.replace(
    f"CASE WHEN a.source='{ORIGINAL.SOURCE}'",
    f"CASE WHEN a.source IN ('{ORIGINAL.SOURCE}','{SOURCE}')",
    1,
)


def upgrade() -> None:
    assert SLOTS != PREVIOUS.SLOTS and GRAPH != ORIGINAL.NEW
    BASE.DDL._execute(SLOTS + ELIGIBLE + FORMAL)
    BASE.DDL._execute(BASE.DDL.replacement_sql(BASE.PREVIOUS.FUNCTION, ORIGINAL.NEW, GRAPH))
    BASE.DDL._execute(f"""
        CREATE TRIGGER trg_formal_replacement_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS})) THEN
            RAISE EXCEPTION 'preserve the formal replacement history' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_formal_replacement_immutable ON evidence;
    """)
    BASE.DDL._execute(BASE.DDL.replacement_sql(BASE.PREVIOUS.FUNCTION, GRAPH, ORIGINAL.NEW))
    BASE.DDL._execute(ORIGINAL.FORMAL.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1))
    BASE.DDL._execute(PREVIOUS.SLOTS)
    BASE.DDL._execute("DROP FUNCTION gridcrew_m3_formal_replacement_task(uuid,uuid);")
