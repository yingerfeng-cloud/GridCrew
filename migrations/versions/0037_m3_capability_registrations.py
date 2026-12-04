"""Independent immutable SkillRun/ToolCall registrations; no calls or scheduler."""

from typing import Any

from alembic import context, op

revision = "0037_m3_capability_registrations"
down_revision = "0036_m3_evaluation_case_tasks"
branch_labels = None
depends_on = None

DDL = r"""
CREATE TABLE skill_runs (
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    task_id UUID NOT NULL,
    release_id UUID NOT NULL,
    organization_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    operation_id UUID NOT NULL,
    decision_evidence_id UUID NOT NULL,
    capability_id UUID NOT NULL,
    capability_version INTEGER NOT NULL,
    request_hash VARCHAR(64) NOT NULL,
    snapshot JSONB NOT NULL,
    created_by UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_skill_runs_tenant UNIQUE (tenant_id, id),
    CONSTRAINT uq_skill_runs_operation UNIQUE (tenant_id, operation_id),
    CONSTRAINT fk_skill_runs_task FOREIGN KEY(tenant_id, task_id) REFERENCES tasks (tenant_id,
        id),
    CONSTRAINT fk_skill_runs_release FOREIGN KEY(tenant_id, release_id) REFERENCES
        employee_releases
        (tenant_id, id),
    CONSTRAINT fk_skill_runs_workspace FOREIGN KEY(tenant_id, organization_id, workspace_id)
        REFERENCES workspaces (tenant_id, organization_id, id),
    CONSTRAINT fk_skill_runs_operation FOREIGN KEY(tenant_id, operation_id) REFERENCES
        activity_operations (tenant_id, operation_id),
    CONSTRAINT fk_skill_runs_decision FOREIGN KEY(tenant_id, decision_evidence_id) REFERENCES
        evidence (tenant_id, id),
    CONSTRAINT fk_skill_runs_version FOREIGN KEY(tenant_id, capability_id, capability_version)
        REFERENCES skill_versions (tenant_id, object_id, version),
    CONSTRAINT fk_skill_runs_actor FOREIGN KEY(tenant_id, created_by) REFERENCES
        tenant_memberships
        (tenant_id, principal_id),
    CONSTRAINT ck_skill_runs_hash CHECK (request_hash ~ '^[0-9a-f]{64}$' AND capability_version >=
        1),
    CONSTRAINT ck_skill_runs_snapshot CHECK (jsonb_typeof(snapshot)='object' AND
        octet_length(snapshot::text)<=65536)
)

;

CREATE TABLE tool_calls (
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    task_id UUID NOT NULL,
    release_id UUID NOT NULL,
    organization_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    operation_id UUID NOT NULL,
    decision_evidence_id UUID NOT NULL,
    capability_id UUID NOT NULL,
    capability_version INTEGER NOT NULL,
    request_hash VARCHAR(64) NOT NULL,
    snapshot JSONB NOT NULL,
    created_by UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_tool_calls_tenant UNIQUE (tenant_id, id),
    CONSTRAINT uq_tool_calls_operation UNIQUE (tenant_id, operation_id),
    CONSTRAINT fk_tool_calls_task FOREIGN KEY(tenant_id, task_id) REFERENCES tasks (tenant_id,
        id),
    CONSTRAINT fk_tool_calls_release FOREIGN KEY(tenant_id, release_id) REFERENCES
        employee_releases
        (tenant_id, id),
    CONSTRAINT fk_tool_calls_workspace FOREIGN KEY(tenant_id, organization_id, workspace_id)
        REFERENCES workspaces (tenant_id, organization_id, id),
    CONSTRAINT fk_tool_calls_operation FOREIGN KEY(tenant_id, operation_id) REFERENCES
        activity_operations (tenant_id, operation_id),
    CONSTRAINT fk_tool_calls_decision FOREIGN KEY(tenant_id, decision_evidence_id) REFERENCES
        evidence (tenant_id, id),
    CONSTRAINT fk_tool_calls_version FOREIGN KEY(tenant_id, capability_id, capability_version)
        REFERENCES tool_versions (tenant_id, object_id, version),
    CONSTRAINT fk_tool_calls_actor FOREIGN KEY(tenant_id, created_by) REFERENCES
        tenant_memberships
        (tenant_id, principal_id),
    CONSTRAINT ck_tool_calls_hash CHECK (request_hash ~ '^[0-9a-f]{64}$' AND capability_version >=
        1),
    CONSTRAINT ck_tool_calls_snapshot CHECK (jsonb_typeof(snapshot)='object' AND
        octet_length(snapshot::text)<=65536)
)

;
CREATE FUNCTION gridcrew_capability_registration_graph() RETURNS trigger LANGUAGE plpgsql AS $$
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
CREATE FUNCTION gridcrew_capability_registration_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'capability registrations are immutable facts' USING ERRCODE='23514';
END $$;
CREATE FUNCTION gridcrew_capability_operation_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.operation_type IN ('skill_run','tool_call') THEN
        IF TG_OP='DELETE' THEN
            RAISE EXCEPTION 'capability operations retain their identity' USING ERRCODE='23514';
        END IF;
        IF (OLD.tenant_id,OLD.operation_id,OLD.task_id,OLD.operation_type,OLD.target_type,
            OLD.target_id,OLD.request_hash,OLD.first_run_id,OLD.created_at) IS DISTINCT FROM
           (NEW.tenant_id,NEW.operation_id,NEW.task_id,NEW.operation_type,NEW.target_type,
            NEW.target_id,NEW.request_hash,NEW.first_run_id,NEW.created_at) THEN
            RAISE EXCEPTION 'capability operation identity is immutable' USING ERRCODE='23514';
        END IF;
    ELSIF TG_OP='UPDATE' AND NEW.operation_type IN ('skill_run','tool_call') THEN
        RAISE EXCEPTION 'cannot reclassify an operation as a capability' USING ERRCODE='23514';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_skill_runs_graph BEFORE INSERT ON skill_runs
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_registration_graph();
CREATE TRIGGER trg_tool_calls_graph BEFORE INSERT ON tool_calls
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_registration_graph();
CREATE TRIGGER trg_skill_runs_guard BEFORE UPDATE OR DELETE ON skill_runs
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_registration_guard();
CREATE TRIGGER trg_tool_calls_guard BEFORE UPDATE OR DELETE ON tool_calls
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_registration_guard();
CREATE TRIGGER trg_capability_operation_guard BEFORE UPDATE OR DELETE ON activity_operations
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_operation_guard();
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
           OR EXISTS (SELECT 1 FROM activity_operations WHERE operation_type IN
               ('skill_run','tool_call')) THEN
            RAISE EXCEPTION 'capability history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TRIGGER trg_capability_operation_guard ON activity_operations;
    DROP FUNCTION gridcrew_capability_operation_guard();
    DROP TABLE tool_calls,skill_runs;
    DROP FUNCTION gridcrew_capability_registration_guard();
    DROP FUNCTION gridcrew_capability_registration_graph();
    """)
