"""Append-only capability admissions, native references and bounded counters."""

from typing import Any

from alembic import context, op

revision = "0038_m3_capability_attempts"
down_revision = "0037_m3_capability_registrations"
branch_labels = None
depends_on = None

DDL = r"""
CREATE TABLE skill_attempts (
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    registration_id UUID NOT NULL,
    task_id UUID NOT NULL,
    number INTEGER NOT NULL,
    run_generation INTEGER NOT NULL,
    namespace VARCHAR(256) NOT NULL,
    workflow_id VARCHAR(256) NOT NULL,
    native_run_id VARCHAR(64) NOT NULL,
    native_activity_id VARCHAR(256) NOT NULL,
    native_attempt INTEGER NOT NULL,
    snapshot JSONB NOT NULL,
    checksum VARCHAR(64) NOT NULL,
    admitted_by UUID NOT NULL,
    admitted_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_skill_attempts_tenant UNIQUE (tenant_id, id),
    CONSTRAINT uq_skill_attempts_number UNIQUE (tenant_id, registration_id, number),
    CONSTRAINT uq_skill_attempts_native UNIQUE (tenant_id, registration_id, namespace,
        native_run_id, native_activity_id, native_attempt),
    CONSTRAINT fk_skill_attempts_registration FOREIGN KEY(tenant_id, registration_id) REFERENCES
        skill_runs (tenant_id, id),
    CONSTRAINT fk_skill_attempts_native_run FOREIGN KEY(tenant_id, task_id, native_run_id)
        REFERENCES workflow_execution_runs (tenant_id, task_id, run_id),
    CONSTRAINT fk_skill_attempts_actor FOREIGN KEY(tenant_id, admitted_by) REFERENCES
        tenant_memberships (tenant_id, principal_id),
    CONSTRAINT ck_skill_attempts_number CHECK (number BETWEEN 1 AND 3 AND native_attempt BETWEEN 1
        AND 3 AND run_generation>=1),
    CONSTRAINT ck_skill_attempts_snapshot CHECK (checksum ~ '^[0-9a-f]{64}$' AND
        jsonb_typeof(snapshot)='object' AND octet_length(snapshot::text)<=8192)
)

;

CREATE TABLE tool_call_attempts (
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    registration_id UUID NOT NULL,
    task_id UUID NOT NULL,
    number INTEGER NOT NULL,
    run_generation INTEGER NOT NULL,
    namespace VARCHAR(256) NOT NULL,
    workflow_id VARCHAR(256) NOT NULL,
    native_run_id VARCHAR(64) NOT NULL,
    native_activity_id VARCHAR(256) NOT NULL,
    native_attempt INTEGER NOT NULL,
    snapshot JSONB NOT NULL,
    checksum VARCHAR(64) NOT NULL,
    admitted_by UUID NOT NULL,
    admitted_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_tool_call_attempts_tenant UNIQUE (tenant_id, id),
    CONSTRAINT uq_tool_call_attempts_number UNIQUE (tenant_id, registration_id, number),
    CONSTRAINT uq_tool_call_attempts_native UNIQUE (tenant_id, registration_id, namespace,
        native_run_id, native_activity_id, native_attempt),
    CONSTRAINT fk_tool_call_attempts_registration FOREIGN KEY(tenant_id, registration_id)
        REFERENCES tool_calls (tenant_id, id),
    CONSTRAINT fk_tool_call_attempts_native_run FOREIGN KEY(tenant_id, task_id, native_run_id)
        REFERENCES workflow_execution_runs (tenant_id, task_id, run_id),
    CONSTRAINT fk_tool_call_attempts_actor FOREIGN KEY(tenant_id, admitted_by) REFERENCES
        tenant_memberships (tenant_id, principal_id),
    CONSTRAINT ck_tool_call_attempts_number CHECK (number BETWEEN 1 AND 3 AND native_attempt
        BETWEEN 1 AND 3 AND run_generation>=1),
    CONSTRAINT ck_tool_call_attempts_snapshot CHECK (checksum ~ '^[0-9a-f]{64}$' AND
        jsonb_typeof(snapshot)='object' AND octet_length(snapshot::text)<=8192)
)

;
CREATE INDEX ix_tool_call_attempts_task ON tool_call_attempts (tenant_id, task_id);

CREATE FUNCTION gridcrew_capability_attempt_graph() RETURNS trigger LANGUAGE plpgsql AS $$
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

CREATE FUNCTION gridcrew_capability_attempt_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'capability admissions are append only' USING ERRCODE='23514';
END $$;

CREATE FUNCTION gridcrew_capability_attempt_counter() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    expected integer;
    actual integer;
    identity uuid;
BEGIN
    IF TG_TABLE_NAME='activity_operations' THEN
        IF NEW.operation_type NOT IN ('skill_run','tool_call') THEN RETURN NEW; END IF;
        IF NEW.operation_type='skill_run' THEN
            SELECT id INTO identity FROM skill_runs WHERE
                (tenant_id,operation_id)=(NEW.tenant_id,NEW.operation_id);
            SELECT count(*) INTO actual FROM skill_attempts WHERE
                (tenant_id,registration_id)=(NEW.tenant_id,identity);
        ELSE
            SELECT id INTO identity FROM tool_calls WHERE
                (tenant_id,operation_id)=(NEW.tenant_id,NEW.operation_id);
            SELECT count(*) INTO actual FROM tool_call_attempts WHERE
                (tenant_id,registration_id)=(NEW.tenant_id,identity);
        END IF;
        IF identity IS NULL OR NEW.attempt_count IS DISTINCT FROM actual
           OR NEW.attempt_count<OLD.attempt_count THEN
            RAISE EXCEPTION 'capability counter differs from admitted facts' USING
                ERRCODE='23514';
        END IF;
    ELSE
        IF TG_TABLE_NAME='skill_attempts' THEN
            SELECT o.attempt_count INTO expected FROM skill_runs r JOIN activity_operations o
                ON (o.tenant_id,o.operation_id)=(r.tenant_id,r.operation_id)
                WHERE (r.tenant_id,r.id)=(NEW.tenant_id,NEW.registration_id);
            SELECT count(*) INTO actual FROM skill_attempts WHERE
                (tenant_id,registration_id)=(NEW.tenant_id,NEW.registration_id);
        ELSE
            SELECT o.attempt_count INTO expected FROM tool_calls r JOIN activity_operations o
                ON (o.tenant_id,o.operation_id)=(r.tenant_id,r.operation_id)
                WHERE (r.tenant_id,r.id)=(NEW.tenant_id,NEW.registration_id);
            SELECT count(*) INTO actual FROM tool_call_attempts WHERE
                (tenant_id,registration_id)=(NEW.tenant_id,NEW.registration_id);
        END IF;
        IF expected IS DISTINCT FROM actual THEN
            RAISE EXCEPTION 'admission and original counter must commit together' USING
                ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_skill_attempts_graph BEFORE INSERT ON skill_attempts
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_attempt_graph();
CREATE TRIGGER trg_tool_attempts_graph BEFORE INSERT ON tool_call_attempts
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_attempt_graph();
CREATE TRIGGER trg_skill_attempts_guard BEFORE UPDATE OR DELETE ON skill_attempts
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_attempt_guard();
CREATE TRIGGER trg_tool_attempts_guard BEFORE UPDATE OR DELETE ON tool_call_attempts
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_attempt_guard();
CREATE CONSTRAINT TRIGGER trg_skill_attempts_counter AFTER INSERT ON skill_attempts
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
        gridcrew_capability_attempt_counter();
CREATE CONSTRAINT TRIGGER trg_tool_attempts_counter AFTER INSERT ON tool_call_attempts
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
        gridcrew_capability_attempt_counter();
CREATE TRIGGER trg_capability_counter_guard AFTER UPDATE OF attempt_count ON activity_operations
    FOR EACH ROW EXECUTE FUNCTION gridcrew_capability_attempt_counter();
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
        IF EXISTS (SELECT 1 FROM skill_attempts) OR EXISTS (SELECT 1 FROM tool_call_attempts)
           OR EXISTS (SELECT 1 FROM activity_operations WHERE operation_type IN
               ('skill_run','tool_call') AND attempt_count<>0) THEN
            RAISE EXCEPTION 'capability admissions prevent downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    DROP TRIGGER trg_capability_counter_guard ON activity_operations;
    DROP TABLE tool_call_attempts,skill_attempts;
    DROP FUNCTION gridcrew_capability_attempt_counter();
    DROP FUNCTION gridcrew_capability_attempt_guard();
    DROP FUNCTION gridcrew_capability_attempt_graph();
    """)
