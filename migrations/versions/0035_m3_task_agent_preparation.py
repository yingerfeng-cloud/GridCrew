"""Freeze original M3 Task cognition preparations; retain legacy operations unchanged."""

from typing import Any

from alembic import context, op

revision = "0035_m3_task_agent_preparation"
down_revision = "0034_m3_model_preparation"
branch_labels = None
depends_on = None

DDL = """
CREATE FUNCTION gridcrew_task_agent_inputs_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.input_manifest->>'schema_version'='2'
        OR (TG_OP='UPDATE' AND NEW.input_manifest->>'schema_version'='2') THEN
        RAISE EXCEPTION 'M3 Task inputs are immutable; use an input revision'
            USING ERRCODE='23514';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_task_agent_inputs_guard BEFORE UPDATE OR DELETE ON tasks
    FOR EACH ROW EXECUTE FUNCTION gridcrew_task_agent_inputs_guard();

CREATE FUNCTION gridcrew_task_agent_preparation_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.operation_type='task_agent_prepare'
        OR OLD.external_receipt->>'profile'='gridcrew.task.agent.preparation.v1' THEN
        RAISE EXCEPTION 'Task Agent preparation is immutable' USING ERRCODE='23514';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_task_agent_preparation_guard BEFORE UPDATE OR DELETE ON activity_operations
    FOR EACH ROW EXECUTE FUNCTION gridcrew_task_agent_preparation_guard();

CREATE FUNCTION gridcrew_task_agent_preparation_graph() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE d jsonb; b jsonb; c jsonb; item jsonb;
BEGIN
    d:=NEW.external_receipt; b:=d->'bootstrap'; c:=b->'inputs'->'context';
    IF NEW.operation_type IS DISTINCT FROM 'task_agent_prepare'
        AND d->>'profile' IS DISTINCT FROM 'gridcrew.task.agent.preparation.v1'
        THEN RETURN NEW; END IF;
    IF NEW.operation_type IS DISTINCT FROM 'task_agent_prepare'
        OR NEW.target_type IS DISTINCT FROM 'employee_release'
        OR NEW.state IS DISTINCT FROM 'applied'
        OR d->>'profile' IS DISTINCT FROM 'gridcrew.task.agent.preparation.v1'
        OR d->>'tenant_id' IS DISTINCT FROM NEW.tenant_id::text
        OR d->>'task_id' IS DISTINCT FROM NEW.task_id::text
        OR d->>'first_run_id' IS DISTINCT FROM NEW.first_run_id
        OR NEW.completed_run_id IS DISTINCT FROM NEW.first_run_id
        OR c->>'owner_type' IS DISTINCT FROM 'task'
        OR c->>'owner_id' IS DISTINCT FROM NEW.task_id::text
        OR c->'scope'->>'tenant_id' IS DISTINCT FROM NEW.tenant_id::text
        OR c->'release'->>'object_id' IS DISTINCT FROM NEW.target_id::text
        OR c->>'input_digest' IS DISTINCT FROM NEW.request_hash
        OR c->>'input_revision' IS DISTINCT FROM '1'
        OR c->>'logical_step' IS DISTINCT FROM 'initial-plan'
        OR b->'inputs'->>'operation' IS DISTINCT FROM 'plan'
        OR NEW.result_digest IS NULL OR NEW.result_digest !~ '^[0-9a-f]{64}$'
        OR jsonb_typeof(d) IS DISTINCT FROM 'object'
        OR jsonb_typeof(b) IS DISTINCT FROM 'object'
        OR b->>'schema_version' IS DISTINCT FROM '1'
        OR jsonb_typeof(b->'max_steps') IS DISTINCT FROM 'number'
        OR jsonb_typeof(b->'max_tool_operations') IS DISTINCT FROM 'number'
        OR jsonb_typeof(b->'max_automatic_seconds') IS DISTINCT FROM 'number'
        OR jsonb_typeof(b->'require_approval') IS DISTINCT FROM 'boolean'
        OR jsonb_typeof(d->'prepared_at') IS DISTINCT FROM 'string'
        OR jsonb_typeof(b->'inputs'->'deadline') IS DISTINCT FROM 'string'
        OR jsonb_typeof(b->'inputs'->'input_references') IS DISTINCT FROM 'array'
        OR octet_length(d::text)>65536
        OR (b->>'max_steps')::integer NOT BETWEEN 1 AND 8
        OR (b->>'max_tool_operations')::integer NOT BETWEEN 1 AND 4
        OR (b->>'max_automatic_seconds')::integer NOT BETWEEN 1 AND 300
        OR (b->'inputs'->>'deadline')::timestamptz IS DISTINCT FROM
            (d->>'prepared_at')::timestamptz
                + (b->>'max_automatic_seconds')::integer * interval '1 second'
    THEN
        RAISE EXCEPTION 'invalid Task Agent preparation shape' USING ERRCODE='23514';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM tasks t
        JOIN employee_releases r ON (r.tenant_id,r.id)=(t.tenant_id,t.employee_release_id)
        JOIN workflow_execution_chains ch ON (ch.tenant_id,ch.task_id)=(t.tenant_id,t.id)
        JOIN workflow_execution_runs run ON (run.tenant_id,run.task_id,run.run_generation)
            =(ch.tenant_id,ch.task_id,ch.current_generation)
        JOIN model_budget_task_bindings fund ON (fund.tenant_id,fund.task_id)=(t.tenant_id,t.id)
        JOIN model_budget_accounts round_account ON (round_account.tenant_id,round_account.id)
            =(fund.tenant_id,fund.round_account_id)
        WHERE (t.tenant_id,t.id,t.employee_release_id)=(NEW.tenant_id,NEW.task_id,NEW.target_id)
            AND t.input_digest=NEW.request_hash AND t.input_manifest->>'schema_version'='2'
            AND c->>'purpose'=t.input_manifest->>'purpose'
            AND c->>'actor_principal_id'=t.input_manifest->>'execution_principal_id'
            AND c->'scope'->>'organization_id'=t.organization_id::text
            AND c->'scope'->>'workspace_id'=t.workspace_id::text
            AND r.source_kind='assembly' AND r.status='executable'
            AND c->'release'->>'checksum'=r.checksum
            AND c->'release'->>'version'=r.release_version::text
            AND b->'inputs'->'policy'=r.snapshot->'content'->'model_policy'
            AND b->'inputs'->'input_references'=
                jsonb_build_array(t.input_manifest->'goal_input') || t.input_manifest->'sources'
            AND (NOT (t.risk_level IN ('high','critical')
                OR t.input_manifest->'require_approval'='true'::jsonb)
                OR b->'require_approval'='true'::jsonb)
            AND ch.workflow_id=d->>'workflow_id' AND ch.current_run_id=NEW.first_run_id
            AND ch.namespace=d->>'namespace'
            AND run.run_id=NEW.first_run_id AND run.closed_at IS NULL AND run.close_status IS NULL
            AND ch.worker_build_id=d->>'workflow_build_id'
            AND run.worker_build_id=d->>'workflow_build_id'
            AND ch.current_generation=(c->>'run_generation')::integer
            AND fund.profile_key='m3-acceptance-v1'
            AND round_account.profile_key=fund.profile_key AND round_account.kind='round'
            AND round_account.limit_amount>0 AND round_account.limit_amount<=30
            AND NOT EXISTS (SELECT 1 FROM input_revisions i
                WHERE (i.tenant_id,i.task_id)=(t.tenant_id,t.id))
    ) THEN
        RAISE EXCEPTION 'Task Agent preparation differs from its actual Task/run/funding'
            USING ERRCODE='23514';
    END IF;
    FOR item IN SELECT value FROM jsonb_array_elements(b->'inputs'->'input_references') LOOP
        IF NOT EXISTS (
            SELECT 1 FROM task_input_artifacts i
            JOIN artifact_versions v ON (v.tenant_id,v.artifact_id,v.version)
                =(i.tenant_id,i.artifact_id,i.artifact_version)
            WHERE (i.tenant_id,i.task_id)=(NEW.tenant_id,NEW.task_id)
                AND i.artifact_id=(item->>'artifact_id')::uuid
                AND i.artifact_version=(item->>'artifact_version')::integer
                AND v.checksum=item->>'checksum'
        ) THEN
            RAISE EXCEPTION 'Task Agent preparation input differs from real Artifact version'
                USING ERRCODE='23514';
        END IF;
    END LOOP;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER trg_task_agent_preparation_graph
    AFTER INSERT OR UPDATE ON activity_operations
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION gridcrew_task_agent_preparation_graph();
"""


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def upgrade() -> None:
    _execute(DDL)


def downgrade() -> None:
    _execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM activity_operations WHERE operation_type='task_agent_prepare'
            OR external_receipt->>'profile'='gridcrew.task.agent.preparation.v1')
            OR EXISTS (SELECT 1 FROM tasks WHERE input_manifest->>'schema_version'='2') THEN
            RAISE EXCEPTION 'Task Agent history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TRIGGER trg_task_agent_preparation_graph ON activity_operations;
    DROP TRIGGER trg_task_agent_preparation_guard ON activity_operations;
    DROP TRIGGER trg_task_agent_inputs_guard ON tasks;
    DROP FUNCTION gridcrew_task_agent_preparation_graph();
    DROP FUNCTION gridcrew_task_agent_preparation_guard();
    DROP FUNCTION gridcrew_task_agent_inputs_guard();
    """)
