"""Rebind the unused V58 formal opening to the approved successor Task."""

# ruff: noqa: S608 -- exact identities from the original V58 history.
from importlib import import_module

revision = "0149_m3_v58_zero_send_retry"
down_revision = "0148_m3_formal_replacement"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0148_m3_formal_replacement")
FAILED_TASK = "af6cf8b7-9401-5782-a5ad-e6a3f5ea9441"
FAILED_RUN = "01a21d61-cb7f-7972-943f-1fcc493197c3"
BUSINESS_KEY = "m3-v58-file-first-zero-send-retry-20261127"
_, _, USE_ID, _ = PREVIOUS.BASE.identities(PREVIOUS.SOURCE)

OLD = PREVIOUS.ELIGIBLE.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
KEY_FILTER = f"current_task.business_key='{PREVIOUS.BUSINESS_KEY}'"
assert OLD.count(KEY_FILTER) == 1
ELIGIBLE = OLD.replace(
    KEY_FILTER,
    f"""current_task.business_key='{BUSINESS_KEY}'
          AND EXISTS (
              SELECT 1 FROM tasks failed_task
              JOIN formal_task_bindings failed_binding
                ON (failed_binding.tenant_id,failed_binding.task_id)=
                   (failed_task.tenant_id,failed_task.id)
              JOIN workflow_execution_runs failed_native
                ON (failed_native.tenant_id,failed_native.task_id)=
                   (failed_binding.tenant_id,failed_binding.task_id)
              WHERE failed_task.tenant_id=p_tenant AND failed_task.id='{FAILED_TASK}'
                AND failed_task.business_key='{PREVIOUS.BUSINESS_KEY}'
                AND failed_native.run_id='{FAILED_RUN}' AND failed_native.run_generation=1
                AND failed_native.close_status='failed' AND failed_native.close_event_id IS NOT NULL
                AND failed_native.closed_at IS NOT NULL
                AND (failed_binding.employee_id,failed_binding.workspace_id,
                     failed_binding.release_id,failed_binding.activation_revision,
                     failed_binding.round_account_id)=
                    (original.employee_id,original.workspace_id,original.release_id,
                     original.activation_revision,original.round_account_id)
                AND failed_binding.document->>'input_digest'=original.document->>'input_digest'
                AND NOT EXISTS (SELECT 1 FROM model_calls call JOIN activity_operations activity
                    ON (activity.tenant_id,activity.operation_id)=(call.tenant_id,call.operation_id)
                    WHERE (activity.tenant_id,activity.task_id)=
                          (failed_task.tenant_id,failed_task.id))
                AND NOT EXISTS (SELECT 1 FROM task_deliverables delivery
                    WHERE (delivery.tenant_id,delivery.task_id)=
                          (failed_task.tenant_id,failed_task.id))
          )
          AND NOT EXISTS (SELECT 1 FROM evidence consumed WHERE consumed.id='{USE_ID}'
              AND (consumed.tenant_id<>p_tenant OR
                   consumed.verification_details->>'task_id' IS DISTINCT FROM p_task::text))""",
    1,
)


def upgrade() -> None:
    PREVIOUS.BASE.DDL._execute(ELIGIBLE)


def downgrade() -> None:
    PREVIOUS.BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM tasks WHERE business_key='{BUSINESS_KEY}') THEN
            RAISE EXCEPTION 'preserve the zero-send successor history' USING ERRCODE='23514';
        END IF; END $$;
        {OLD}
    """)
