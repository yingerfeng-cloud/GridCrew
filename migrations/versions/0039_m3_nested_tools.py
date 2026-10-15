"""Bind nested Tools to original Skill runs/attempts, sharing the existing Task cap."""

from typing import Any

from alembic import context, op

revision = "0039_m3_nested_tools"
down_revision = "0038_m3_capability_attempts"
branch_labels = None
depends_on = None

DDL = r"""
ALTER TABLE tool_calls ADD COLUMN parent_skill_run_id UUID,
    ADD COLUMN tool_slot VARCHAR(128), ADD COLUMN native_request_hash VARCHAR(64),
    ADD CONSTRAINT fk_tool_calls_parent_skill FOREIGN KEY(tenant_id,parent_skill_run_id)
        REFERENCES skill_runs(tenant_id,id),
    ADD CONSTRAINT ck_tool_calls_parent_binding CHECK (
        (parent_skill_run_id IS NULL AND tool_slot IS NULL AND native_request_hash IS NULL)
        OR (parent_skill_run_id IS NOT NULL AND tool_slot IS NOT NULL AND length(tool_slot)>0
            AND native_request_hash IS NOT NULL AND native_request_hash ~ '^[0-9a-f]{64}$'));
ALTER TABLE tool_call_attempts ADD COLUMN parent_skill_attempt_id UUID,
    ADD CONSTRAINT fk_tool_attempts_parent_skill FOREIGN KEY(tenant_id,parent_skill_attempt_id)
        REFERENCES skill_attempts(tenant_id,id);

CREATE OR REPLACE FUNCTION gridcrew_capability_registration_graph() RETURNS trigger
    LANGUAGE plpgsql AS $$
DECLARE
    kind text := CASE WHEN TG_TABLE_NAME='skill_runs' THEN 'skill' ELSE 'tool' END;
    version_checksum text;
    parent record;
BEGIN

    IF TG_TABLE_NAME='tool_calls' THEN
        IF NEW.parent_skill_run_id IS NOT NULL THEN
            SELECT * INTO parent FROM skill_runs WHERE
                (tenant_id,id)=(NEW.tenant_id,NEW.parent_skill_run_id);
            SELECT checksum INTO version_checksum FROM tool_versions WHERE
                (tenant_id,object_id,version)=(NEW.tenant_id,NEW.capability_id,NEW.capability_version);
            IF parent.id IS NULL OR version_checksum IS NULL
               OR (parent.task_id,parent.release_id,parent.organization_id,parent.workspace_id,
                   parent.created_by,parent.decision_evidence_id) IS DISTINCT FROM
                  (NEW.task_id,NEW.release_id,NEW.organization_id,NEW.workspace_id,
                   NEW.created_by,NEW.decision_evidence_id)
               OR NEW.snapshot->'parent' IS DISTINCT FROM parent.snapshot
               OR NEW.native_request_hash IS DISTINCT FROM parent.request_hash
               OR NEW.snapshot->'tool'->>'kind' IS DISTINCT FROM 'tool'
               OR NEW.snapshot->'tool'->>'tenant_id' IS DISTINCT FROM NEW.tenant_id::text
               OR NEW.snapshot->'tool'->>'object_id' IS DISTINCT FROM NEW.capability_id::text
               OR (NEW.snapshot->'tool'->>'version')::integer IS DISTINCT FROM
                   NEW.capability_version
               OR NEW.snapshot->'tool'->>'checksum' IS DISTINCT FROM version_checksum
               OR NOT EXISTS (
                   SELECT 1 FROM activity_operations o WHERE
                       (o.tenant_id,o.operation_id,o.task_id,o.operation_type,o.target_type,
                        o.target_id,o.request_hash)=
                       (NEW.tenant_id,NEW.operation_id,NEW.task_id,'tool_call','tool',
                        NEW.capability_id,NEW.request_hash)
                       AND o.state='claimed' AND o.attempt_count=0
               )
               OR NOT EXISTS (
                   SELECT 1 FROM employee_releases r,
                       jsonb_array_elements(r.snapshot->'dependency_manifest'->'nodes') n,
                       jsonb_array_elements(n->'dependencies') d
                   WHERE (r.tenant_id,r.id)=(NEW.tenant_id,NEW.release_id)
                       AND n->'descriptor'->'reference'=parent.snapshot->'step'->'capability'
                       AND d->'reference'=NEW.snapshot->'tool'
                       AND d->>'binding_id'=NEW.tool_slot
                       AND EXISTS (
                           SELECT 1 FROM
                               jsonb_array_elements(r.snapshot->'dependency_manifest'->'nodes') t
                           WHERE t->'descriptor'=d
                       )
               ) THEN
                RAISE EXCEPTION 'nested Tool differs from its concrete Skill dependency graph'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END IF;
        IF NEW.tool_slot IS NOT NULL OR NEW.native_request_hash IS NOT NULL THEN
            RAISE EXCEPTION 'direct Tool cannot have a nested binding' USING ERRCODE='23514';
        END IF;
    END IF;
    IF kind='skill' THEN
        SELECT checksum INTO version_checksum FROM skill_versions
        WHERE
            (tenant_id,object_id,version)=(NEW.tenant_id,NEW.capability_id,NEW.capability_version);
    ELSE
        SELECT checksum INTO version_checksum FROM tool_versions
        WHERE
            (tenant_id,object_id,version)=(NEW.tenant_id,NEW.capability_id,NEW.capability_version);
    END IF;
    IF version_checksum IS NULL
       OR (NEW.snapshot->'step'->'capability'->>'kind') IS DISTINCT FROM kind
       OR (NEW.snapshot->'step'->'capability'->>'object_id') IS DISTINCT FROM
           NEW.capability_id::text
       OR (NEW.snapshot->'step'->'capability'->>'version')::integer IS DISTINCT FROM
           NEW.capability_version
       OR (NEW.snapshot->'step'->'capability'->>'checksum') IS DISTINCT FROM version_checksum
       OR (NEW.snapshot->'decision'->>'tenant_id') IS DISTINCT FROM NEW.tenant_id::text
       OR (NEW.snapshot->'decision'->>'task_id') IS DISTINCT FROM NEW.task_id::text
       OR (NEW.snapshot->'decision'->'inputs'->'context'->>'owner_id') IS DISTINCT FROM
           NEW.task_id::text
       OR (NEW.snapshot->'decision'->'inputs'->'context'->>'owner_type') IS DISTINCT FROM 'task'
       OR (NEW.snapshot->'decision'->'inputs'->'context'->>'actor_principal_id') IS DISTINCT FROM
           NEW.created_by::text
       OR (NEW.snapshot->'decision'->'inputs'->'context'->'scope'->>'tenant_id') IS DISTINCT FROM
           NEW.tenant_id::text
       OR (NEW.snapshot->'decision'->'inputs'->'context'->'scope'->>'organization_id') IS DISTINCT
           FROM NEW.organization_id::text
       OR (NEW.snapshot->'decision'->'inputs'->'context'->'scope'->>'workspace_id') IS DISTINCT
           FROM NEW.workspace_id::text
       OR (NEW.snapshot->'decision'->'inputs'->'context'->'release'->>'object_id') IS DISTINCT
           FROM NEW.release_id::text
       OR (NEW.snapshot->'decision'->'cognition'->'decision'->>'evidence_id') IS DISTINCT FROM
           NEW.decision_evidence_id::text
       OR NOT EXISTS (
          SELECT 1 FROM tasks t
          JOIN employee_releases r ON (r.tenant_id,r.id)=(t.tenant_id,t.employee_release_id)
          JOIN activity_operations o ON
              (o.tenant_id,o.operation_id)=(NEW.tenant_id,NEW.operation_id)
          JOIN evidence e ON (e.tenant_id,e.id)=(NEW.tenant_id,NEW.decision_evidence_id)
          JOIN model_calls c ON (c.tenant_id,c.id)=
              (e.tenant_id,(e.verification_details->>'call_id')::uuid)
          WHERE (t.tenant_id,t.id,t.employee_release_id,t.organization_id,t.workspace_id)=
                (NEW.tenant_id,NEW.task_id,NEW.release_id,NEW.organization_id,NEW.workspace_id)
            AND (o.task_id,o.target_type,o.target_id,o.request_hash)=
                (t.id,kind,NEW.capability_id,NEW.request_hash)
            AND o.operation_type=CASE WHEN kind='skill' THEN 'skill_run' ELSE 'tool_call' END
            AND e.source_kind='agent_decision_validation_v1'
            AND e.source='gridcrew.agent-runtime.decision-validation.v1'
            AND e.verification_status='verified'
            AND (e.organization_id,e.workspace_id)=(NEW.organization_id,NEW.workspace_id)
            AND
                e.checksum=(NEW.snapshot->'decision'->'cognition'->'decision'->>'evidence_checksum')
            AND e.verification_details->>'result'='checked_candidate'
            AND NEW.snapshot->'decision'->'cognition'->'decision'->>'result'='checked_candidate'
            AND NEW.snapshot->'decision'->'cognition'->'invocation'->>'state'='candidate'
            AND c.request_hash=NEW.snapshot->'decision'->'cognition'->'invocation'->>'request_hash'
            AND (c.request_body-ARRAY['call_key','request_hash','budget_reservation_id']::text[])=
                (NEW.snapshot->'decision'->'inputs')
            AND e.verification_details->>'task_id'=NEW.task_id::text
            AND
                e.verification_details->'identity'=NEW.snapshot->'decision'->'cognition'->'decision'->'identity'
            AND
                e.verification_details->>'call_id'=NEW.snapshot->'decision'->'cognition'->'invocation'->>'call_id'
            AND
                e.verification_details->>'receipt_id'=NEW.snapshot->'decision'->'cognition'->'invocation'->>'receipt_id'
            AND r.checksum=(NEW.snapshot->'decision'->'inputs'->'context'->'release'->>'checksum')
       ) THEN
       RAISE EXCEPTION 'capability registration differs from its concrete source graph' USING
           ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE OR REPLACE FUNCTION gridcrew_capability_attempt_graph() RETURNS trigger
    LANGUAGE plpgsql AS $$
DECLARE
    registration record;
    operation record;
    actual integer;
    used integer;
    native_hash text;
    binding jsonb := NEW.snapshot->'binding';
BEGIN
    PERFORM
        pg_advisory_xact_lock(hashtextextended('capability-attempt-task:'||NEW.tenant_id::text||':'||NEW.task_id::text,0));
    IF TG_TABLE_NAME='skill_attempts' THEN
        SELECT * INTO registration FROM skill_runs WHERE
            (tenant_id,id)=(NEW.tenant_id,NEW.registration_id);
        native_hash := registration.request_hash;
        SELECT count(*) INTO actual FROM skill_attempts WHERE
            (tenant_id,registration_id)=(NEW.tenant_id,NEW.registration_id);
    ELSE
        SELECT * INTO registration FROM tool_calls WHERE
            (tenant_id,id)=(NEW.tenant_id,NEW.registration_id);
        native_hash := COALESCE(registration.native_request_hash,registration.request_hash);
        IF registration.parent_skill_run_id IS NOT NULL THEN
            IF NOT EXISTS (
                SELECT 1 FROM skill_attempts p JOIN skill_runs s
                    ON (s.tenant_id,s.id)=(p.tenant_id,p.registration_id)
                    JOIN activity_operations o ON
                        (o.tenant_id,o.operation_id)=(s.tenant_id,s.operation_id)
                WHERE (p.tenant_id,p.id,p.registration_id,p.task_id,p.admitted_by)=
                    (NEW.tenant_id,NEW.parent_skill_attempt_id,registration.parent_skill_run_id,
                     NEW.task_id,NEW.admitted_by)
                    AND p.snapshot=NEW.snapshot AND p.checksum=NEW.checksum
                    AND p.number<=o.attempt_count AND o.state='claimed'
            ) THEN
                RAISE EXCEPTION 'nested Tool requires its exact admitted Skill attempt'
                    USING ERRCODE='23514';
            END IF;
        ELSIF NEW.parent_skill_attempt_id IS NOT NULL THEN
            RAISE EXCEPTION 'direct Tool cannot have a Skill attempt' USING ERRCODE='23514';
        END IF;
        SELECT count(*) INTO actual FROM tool_call_attempts WHERE
            (tenant_id,registration_id)=(NEW.tenant_id,NEW.registration_id);
        SELECT count(*) INTO used FROM tool_call_attempts WHERE
            (tenant_id,task_id)=(NEW.tenant_id,NEW.task_id);
        IF used>=4 THEN
            RAISE EXCEPTION 'Task tool admission budget exhausted' USING ERRCODE='23514';
        END IF;
    END IF;
    SELECT * INTO operation FROM activity_operations WHERE
        (tenant_id,operation_id)=(NEW.tenant_id,registration.operation_id);
    IF registration.id IS NULL OR operation.operation_id IS NULL
       OR registration.task_id IS DISTINCT FROM NEW.task_id
       OR registration.created_by IS DISTINCT FROM NEW.admitted_by
       OR NEW.number IS DISTINCT FROM actual+1 OR actual>=3
       OR operation.attempt_count IS DISTINCT FROM actual
       OR operation.state IS DISTINCT FROM 'claimed'
       OR NEW.snapshot->>'request_checksum' IS DISTINCT FROM native_hash
       OR NEW.snapshot->>'activity_id' IS DISTINCT FROM NEW.native_activity_id
       OR (NEW.snapshot->>'attempt')::integer IS DISTINCT FROM NEW.native_attempt
       OR binding->>'namespace' IS DISTINCT FROM NEW.namespace
       OR binding->>'workflow_id' IS DISTINCT FROM NEW.workflow_id
       OR binding->>'run_id' IS DISTINCT FROM NEW.native_run_id
       OR (binding->>'run_generation')::integer IS DISTINCT FROM NEW.run_generation
       OR NOT EXISTS (
           SELECT 1 FROM workflow_execution_chains c JOIN workflow_execution_runs r
               ON (r.tenant_id,r.task_id,r.run_id)=(c.tenant_id,c.task_id,c.current_run_id)
           WHERE
               (c.tenant_id,c.task_id,c.namespace,c.workflow_id,c.current_run_id,c.current_generation)=
               (NEW.tenant_id,NEW.task_id,NEW.namespace,NEW.workflow_id,NEW.native_run_id,NEW.run_generation)
             AND c.workflow_type=binding->>'workflow_type'
             AND c.task_queue=binding->>'workflow_task_queue'
             AND c.worker_build_id=binding->>'workflow_build_id'
             AND r.worker_build_id=c.worker_build_id AND r.run_generation=c.current_generation
             AND r.closed_at IS NULL AND r.close_status IS NULL
       ) THEN
        RAISE EXCEPTION 'invalid capability admission graph' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
"""

PREVIOUS_FUNCTIONS = r"""
CREATE OR REPLACE FUNCTION gridcrew_capability_registration_graph() RETURNS trigger
    LANGUAGE plpgsql AS $$
DECLARE
    kind text := CASE WHEN TG_TABLE_NAME='skill_runs' THEN 'skill' ELSE 'tool' END;
    version_checksum text;
BEGIN
    IF kind='skill' THEN
        SELECT checksum INTO version_checksum FROM skill_versions
        WHERE
            (tenant_id,object_id,version)=(NEW.tenant_id,NEW.capability_id,NEW.capability_version);
    ELSE
        SELECT checksum INTO version_checksum FROM tool_versions
        WHERE
            (tenant_id,object_id,version)=(NEW.tenant_id,NEW.capability_id,NEW.capability_version);
    END IF;
    IF version_checksum IS NULL
       OR (NEW.snapshot->'step'->'capability'->>'kind') IS DISTINCT FROM kind
       OR (NEW.snapshot->'step'->'capability'->>'object_id') IS DISTINCT FROM
           NEW.capability_id::text
       OR (NEW.snapshot->'step'->'capability'->>'version')::integer IS DISTINCT FROM
           NEW.capability_version
       OR (NEW.snapshot->'step'->'capability'->>'checksum') IS DISTINCT FROM version_checksum
       OR (NEW.snapshot->'decision'->>'tenant_id') IS DISTINCT FROM NEW.tenant_id::text
       OR (NEW.snapshot->'decision'->>'task_id') IS DISTINCT FROM NEW.task_id::text
       OR (NEW.snapshot->'decision'->'inputs'->'context'->>'owner_id') IS DISTINCT FROM
           NEW.task_id::text
       OR (NEW.snapshot->'decision'->'inputs'->'context'->>'owner_type') IS DISTINCT FROM 'task'
       OR (NEW.snapshot->'decision'->'inputs'->'context'->>'actor_principal_id') IS DISTINCT FROM
           NEW.created_by::text
       OR (NEW.snapshot->'decision'->'inputs'->'context'->'scope'->>'tenant_id') IS DISTINCT FROM
           NEW.tenant_id::text
       OR (NEW.snapshot->'decision'->'inputs'->'context'->'scope'->>'organization_id') IS DISTINCT
           FROM NEW.organization_id::text
       OR (NEW.snapshot->'decision'->'inputs'->'context'->'scope'->>'workspace_id') IS DISTINCT
           FROM NEW.workspace_id::text
       OR (NEW.snapshot->'decision'->'inputs'->'context'->'release'->>'object_id') IS DISTINCT
           FROM NEW.release_id::text
       OR (NEW.snapshot->'decision'->'cognition'->'decision'->>'evidence_id') IS DISTINCT FROM
           NEW.decision_evidence_id::text
       OR NOT EXISTS (
          SELECT 1 FROM tasks t
          JOIN employee_releases r ON (r.tenant_id,r.id)=(t.tenant_id,t.employee_release_id)
          JOIN activity_operations o ON
              (o.tenant_id,o.operation_id)=(NEW.tenant_id,NEW.operation_id)
          JOIN evidence e ON (e.tenant_id,e.id)=(NEW.tenant_id,NEW.decision_evidence_id)
          JOIN model_calls c ON (c.tenant_id,c.id)=
              (e.tenant_id,(e.verification_details->>'call_id')::uuid)
          WHERE (t.tenant_id,t.id,t.employee_release_id,t.organization_id,t.workspace_id)=
                (NEW.tenant_id,NEW.task_id,NEW.release_id,NEW.organization_id,NEW.workspace_id)
            AND (o.task_id,o.target_type,o.target_id,o.request_hash)=
                (t.id,kind,NEW.capability_id,NEW.request_hash)
            AND o.operation_type=CASE WHEN kind='skill' THEN 'skill_run' ELSE 'tool_call' END
            AND e.source_kind='agent_decision_validation_v1'
            AND e.source='gridcrew.agent-runtime.decision-validation.v1'
            AND e.verification_status='verified'
            AND (e.organization_id,e.workspace_id)=(NEW.organization_id,NEW.workspace_id)
            AND
                e.checksum=(NEW.snapshot->'decision'->'cognition'->'decision'->>'evidence_checksum')
            AND e.verification_details->>'result'='checked_candidate'
            AND NEW.snapshot->'decision'->'cognition'->'decision'->>'result'='checked_candidate'
            AND NEW.snapshot->'decision'->'cognition'->'invocation'->>'state'='candidate'
            AND c.request_hash=NEW.snapshot->'decision'->'cognition'->'invocation'->>'request_hash'
            AND (c.request_body-ARRAY['call_key','request_hash','budget_reservation_id']::text[])=
                (NEW.snapshot->'decision'->'inputs')
            AND e.verification_details->>'task_id'=NEW.task_id::text
            AND
                e.verification_details->'identity'=NEW.snapshot->'decision'->'cognition'->'decision'->'identity'
            AND
                e.verification_details->>'call_id'=NEW.snapshot->'decision'->'cognition'->'invocation'->>'call_id'
            AND
                e.verification_details->>'receipt_id'=NEW.snapshot->'decision'->'cognition'->'invocation'->>'receipt_id'
            AND r.checksum=(NEW.snapshot->'decision'->'inputs'->'context'->'release'->>'checksum')
       ) THEN
       RAISE EXCEPTION 'capability registration differs from its concrete source graph' USING
           ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE OR REPLACE FUNCTION gridcrew_capability_attempt_graph() RETURNS trigger
    LANGUAGE plpgsql AS $$
DECLARE
    registration record;
    operation record;
    actual integer;
    used integer;
    binding jsonb := NEW.snapshot->'binding';
BEGIN
    PERFORM
        pg_advisory_xact_lock(hashtextextended('capability-attempt-task:'||NEW.tenant_id::text||':'||NEW.task_id::text,0));
    IF TG_TABLE_NAME='skill_attempts' THEN
        SELECT * INTO registration FROM skill_runs WHERE
            (tenant_id,id)=(NEW.tenant_id,NEW.registration_id);
        SELECT count(*) INTO actual FROM skill_attempts WHERE
            (tenant_id,registration_id)=(NEW.tenant_id,NEW.registration_id);
    ELSE
        SELECT * INTO registration FROM tool_calls WHERE
            (tenant_id,id)=(NEW.tenant_id,NEW.registration_id);
        SELECT count(*) INTO actual FROM tool_call_attempts WHERE
            (tenant_id,registration_id)=(NEW.tenant_id,NEW.registration_id);
        SELECT count(*) INTO used FROM tool_call_attempts WHERE
            (tenant_id,task_id)=(NEW.tenant_id,NEW.task_id);
        IF used>=4 THEN
            RAISE EXCEPTION 'Task tool admission budget exhausted' USING ERRCODE='23514';
        END IF;
    END IF;
    SELECT * INTO operation FROM activity_operations WHERE
        (tenant_id,operation_id)=(NEW.tenant_id,registration.operation_id);
    IF registration.id IS NULL OR operation.operation_id IS NULL
       OR registration.task_id IS DISTINCT FROM NEW.task_id
       OR registration.created_by IS DISTINCT FROM NEW.admitted_by
       OR NEW.number IS DISTINCT FROM actual+1 OR actual>=3
       OR operation.attempt_count IS DISTINCT FROM actual
       OR operation.state IS DISTINCT FROM 'claimed'
       OR NEW.snapshot->>'request_checksum' IS DISTINCT FROM registration.request_hash
       OR NEW.snapshot->>'activity_id' IS DISTINCT FROM NEW.native_activity_id
       OR (NEW.snapshot->>'attempt')::integer IS DISTINCT FROM NEW.native_attempt
       OR binding->>'namespace' IS DISTINCT FROM NEW.namespace
       OR binding->>'workflow_id' IS DISTINCT FROM NEW.workflow_id
       OR binding->>'run_id' IS DISTINCT FROM NEW.native_run_id
       OR (binding->>'run_generation')::integer IS DISTINCT FROM NEW.run_generation
       OR NOT EXISTS (
           SELECT 1 FROM workflow_execution_chains c JOIN workflow_execution_runs r
               ON (r.tenant_id,r.task_id,r.run_id)=(c.tenant_id,c.task_id,c.current_run_id)
           WHERE
               (c.tenant_id,c.task_id,c.namespace,c.workflow_id,c.current_run_id,c.current_generation)=
               (NEW.tenant_id,NEW.task_id,NEW.namespace,NEW.workflow_id,NEW.native_run_id,NEW.run_generation)
             AND c.workflow_type=binding->>'workflow_type'
             AND c.task_queue=binding->>'workflow_task_queue'
             AND c.worker_build_id=binding->>'workflow_build_id'
             AND r.worker_build_id=c.worker_build_id AND r.run_generation=c.current_generation
             AND r.closed_at IS NULL AND r.close_status IS NULL
       ) THEN
        RAISE EXCEPTION 'invalid capability admission graph' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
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
        IF EXISTS (SELECT 1 FROM skill_runs) OR EXISTS (SELECT 1 FROM tool_calls)
           OR EXISTS (SELECT 1 FROM skill_attempts)
           OR EXISTS (SELECT 1 FROM tool_call_attempts) THEN
            RAISE EXCEPTION 'capability history prevents nested binding downgrade'
                USING ERRCODE='23514';
        END IF;
    END $$;
    """)
    _execute(PREVIOUS_FUNCTIONS)
    _execute("""
    ALTER TABLE tool_call_attempts DROP CONSTRAINT fk_tool_attempts_parent_skill,
        DROP COLUMN parent_skill_attempt_id;
    ALTER TABLE tool_calls DROP CONSTRAINT fk_tool_calls_parent_skill,
        DROP CONSTRAINT ck_tool_calls_parent_binding, DROP COLUMN parent_skill_run_id,
        DROP COLUMN tool_slot, DROP COLUMN native_request_hash;
    """)
