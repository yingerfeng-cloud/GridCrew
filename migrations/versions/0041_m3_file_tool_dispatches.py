"""Immutable native file Tool dispatches; no Task lifecycle changes."""

from typing import Any

from alembic import context, op

revision = "0041_m3_file_tool_dispatches"
down_revision = "0040_m3_capability_results"
branch_labels = None
depends_on = None

DDL = r"""
CREATE TABLE file_tool_dispatches (
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    registration_id UUID NOT NULL,
    attempt_id UUID NOT NULL,
    task_id UUID NOT NULL,
    body JSONB NOT NULL,
    checksum VARCHAR(64) NOT NULL,
    owner_token_digest VARCHAR(64) NOT NULL,
    created_by UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_file_tool_dispatches_tenant UNIQUE (tenant_id, id),
    CONSTRAINT uq_file_tool_dispatches_attempt UNIQUE (tenant_id, attempt_id),
    CONSTRAINT fk_file_tool_dispatches_registration FOREIGN KEY(tenant_id, registration_id)
        REFERENCES tool_calls (tenant_id, id),
    CONSTRAINT fk_file_tool_dispatches_attempt FOREIGN KEY(tenant_id, attempt_id)
        REFERENCES tool_call_attempts (tenant_id, id),
    CONSTRAINT fk_file_tool_dispatches_task FOREIGN KEY(tenant_id, task_id)
        REFERENCES tasks (tenant_id, id),
    CONSTRAINT fk_file_tool_dispatches_actor FOREIGN KEY(tenant_id, created_by)
        REFERENCES tenant_memberships (tenant_id, principal_id),
    CONSTRAINT ck_file_tool_dispatches_hash CHECK (checksum ~ '^[0-9a-f]{64}$'
        AND owner_token_digest ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_file_tool_dispatches_body CHECK (jsonb_typeof(body)='object'
        AND octet_length(body::text)<=16384)
);

CREATE FUNCTION gridcrew_file_tool_dispatch_graph() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    root tool_calls%ROWTYPE;
    admitted tool_call_attempts%ROWTYPE;
    operation activity_operations%ROWTYPE;
    capability jsonb;
    definition jsonb;
    body jsonb := NEW.body;
BEGIN
    SELECT * INTO root FROM tool_calls
        WHERE (tenant_id,id)=(NEW.tenant_id,NEW.registration_id);
    SELECT * INTO admitted FROM tool_call_attempts
        WHERE (tenant_id,id)=(NEW.tenant_id,NEW.attempt_id);
    SELECT * INTO operation FROM activity_operations
        WHERE (tenant_id,operation_id)=(NEW.tenant_id,root.operation_id);
    SELECT snapshot->'definition' INTO definition FROM tool_versions
        WHERE (tenant_id,object_id,version)=
            (NEW.tenant_id,root.capability_id,root.capability_version);
    capability := CASE WHEN root.parent_skill_run_id IS NULL
        THEN root.snapshot->'step'->'capability' ELSE root.snapshot->'tool' END;
    IF root.id IS NULL OR admitted.id IS NULL OR operation.operation_id IS NULL
       OR (root.task_id,admitted.task_id,admitted.registration_id,root.created_by,
           admitted.admitted_by,operation.task_id,operation.state,operation.attempt_count)
          IS DISTINCT FROM (NEW.task_id,NEW.task_id,NEW.registration_id,NEW.created_by,
           NEW.created_by,NEW.task_id,'claimed',admitted.number)
       OR (body->>'registration_id',body->>'attempt_id',body->>'task_id',
           body->>'actor_principal_id',body->>'request_checksum',body->>'binding_id')
          IS DISTINCT FROM (NEW.registration_id::text,NEW.attempt_id::text,NEW.task_id::text,
           NEW.created_by::text,root.request_hash,'gridcrew.m3.artifact.inspect.tool.v1')
       OR body->'capability' IS DISTINCT FROM capability
       OR body->'native_attempt' IS DISTINCT FROM admitted.snapshot
       OR body->>'release_checksum' IS DISTINCT FROM COALESCE(
           root.snapshot#>>'{decision,inputs,context,release,checksum}',
           root.snapshot#>>'{parent,decision,inputs,context,release,checksum}')
       OR body->>'binding_id' IS DISTINCT FROM definition->>'binding_id'
       OR body->>'implementation_digest' IS DISTINCT FROM definition->>'implementation_digest'
       OR body->>'output_schema_checksum' IS DISTINCT FROM definition->>'output_schema_checksum'
       OR (body->>'dispatched_at')::timestamptz IS DISTINCT FROM NEW.created_at
       OR jsonb_typeof(body->'parameters') IS DISTINCT FROM 'object'
       OR jsonb_typeof(body->'parameter_checksum') IS DISTINCT FROM 'string'
       OR (body->>'parameter_checksum') !~ '^[0-9a-f]{64}$'
       OR jsonb_typeof(body->'timeout_seconds') IS DISTINCT FROM 'number'
       OR (body->>'timeout_seconds') !~ '^[0-9]+$'
       OR (body->>'timeout_seconds')::integer NOT BETWEEN 1 AND 300 THEN
        RAISE EXCEPTION 'file Tool dispatch graph differs' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION gridcrew_file_tool_dispatch_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'file Tool dispatch is immutable' USING ERRCODE='23514';
END $$;

CREATE FUNCTION gridcrew_file_tool_result_dispatch() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    definition jsonb;
BEGIN
    SELECT v.snapshot->'definition' INTO definition FROM tool_calls r JOIN tool_versions v
      ON (v.tenant_id,v.object_id,v.version)=(r.tenant_id,r.capability_id,r.capability_version)
      WHERE (r.tenant_id,r.id)=(NEW.tenant_id,NEW.registration_id);
    IF definition->>'binding_id'='gridcrew.m3.artifact.inspect.tool.v1' AND NOT EXISTS (
        SELECT 1 FROM file_tool_dispatches d WHERE
          (d.tenant_id,d.registration_id,d.attempt_id,d.task_id)=
          (NEW.tenant_id,NEW.registration_id,NEW.attempt_id,NEW.task_id)
          AND d.body->'native_attempt'=NEW.body->'native_attempt'
          AND d.body->'capability'=NEW.body->'capability'
          AND d.body->>'parameter_checksum'=NEW.body->>'parameter_checksum'
          AND d.body->>'implementation_digest'=NEW.body->>'implementation_digest'
          AND d.body->>'output_schema_checksum'=NEW.body->>'output_schema_checksum'
          AND d.body->>'request_checksum'=NEW.body->>'request_checksum'
          AND d.created_by::text=NEW.body->>'actor_principal_id'
    ) THEN
        RAISE EXCEPTION 'file Tool result requires its actual dispatch' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_file_tool_dispatch_graph BEFORE INSERT ON file_tool_dispatches
    FOR EACH ROW EXECUTE FUNCTION gridcrew_file_tool_dispatch_graph();
CREATE TRIGGER trg_file_tool_dispatch_guard BEFORE UPDATE OR DELETE ON file_tool_dispatches
    FOR EACH ROW EXECUTE FUNCTION gridcrew_file_tool_dispatch_guard();
CREATE TRIGGER trg_file_tool_result_dispatch BEFORE INSERT ON tool_call_results
    FOR EACH ROW EXECUTE FUNCTION gridcrew_file_tool_result_dispatch();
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
        IF EXISTS (SELECT 1 FROM file_tool_dispatches) THEN
            RAISE EXCEPTION 'file Tool dispatch history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TRIGGER trg_file_tool_result_dispatch ON tool_call_results;
    DROP TABLE file_tool_dispatches;
    DROP FUNCTION gridcrew_file_tool_result_dispatch();
    DROP FUNCTION gridcrew_file_tool_dispatch_guard();
    DROP FUNCTION gridcrew_file_tool_dispatch_graph();
    """)
