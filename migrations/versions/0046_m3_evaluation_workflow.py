"""An immutable original Run command in the existing Temporal transport, no scheduler."""

from typing import Any

from alembic import context, op

revision = "0046_m3_evaluation_workflow"
down_revision = "0045_m3_evaluation_results"
branch_labels = None
depends_on = None

DDL = r"""
ALTER TABLE temporal_dispatch_records DROP CONSTRAINT ck_temporal_dispatch_kind;
ALTER TABLE temporal_dispatch_records ADD CONSTRAINT ck_temporal_dispatch_kind
    CHECK (kind IN ('start','update','signal','schedule_control','evaluation'));
CREATE UNIQUE INDEX uq_temporal_evaluation_run ON temporal_dispatch_records (tenant_id,target_id)
    WHERE kind='evaluation';

CREATE FUNCTION gridcrew_evaluation_intent_source() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE r evaluation_runs%ROWTYPE; actor_kind text;
BEGIN
    IF NEW.kind<>'evaluation' THEN RETURN NEW; END IF;
    SELECT * INTO r FROM evaluation_runs WHERE id=NEW.target_id AND tenant_id=NEW.tenant_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'evaluation command has no original scoped Run'; END IF;
    SELECT actor_type INTO actor_kind FROM principals WHERE id=NEW.actor_id;
    IF NEW.actor_id<>r.requested_by OR
       jsonb_typeof(NEW.payload) IS DISTINCT FROM 'object' OR
       NOT (NEW.payload ?& ARRAY['reference','actor_type','correlation_id','trace_id']) OR
       NEW.payload-ARRAY['reference','actor_type','correlation_id','trace_id']<>'{}'::jsonb OR
       jsonb_typeof(NEW.payload->'reference') IS DISTINCT FROM 'object' OR
       NOT ((NEW.payload->'reference') ?& ARRAY['schema_version','tenant_id','run_id',
           'run_checksum','command_id']) OR
       (NEW.payload->'reference')-ARRAY['schema_version','tenant_id','run_id',
           'run_checksum','command_id']<>'{}'::jsonb OR
       NEW.payload#>>'{reference,schema_version}' IS DISTINCT FROM '1' OR
       NEW.payload#>>'{reference,tenant_id}' IS DISTINCT FROM NEW.tenant_id::text OR
       NEW.payload#>>'{reference,run_id}' IS DISTINCT FROM r.id::text OR
       NEW.payload#>>'{reference,run_checksum}' IS DISTINCT FROM r.checksum OR
       NEW.payload#>>'{reference,command_id}' IS DISTINCT FROM NEW.command_id::text OR
       NEW.payload->>'actor_type' IS DISTINCT FROM actor_kind OR
       length(NEW.payload->>'correlation_id') NOT BETWEEN 1 AND 256 OR
       length(NEW.payload->>'trace_id') NOT BETWEEN 1 AND 256 OR
       octet_length(NEW.payload::text)>4096 THEN
        RAISE EXCEPTION 'evaluation command differs from original Run/requester';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER evaluation_intent_source BEFORE INSERT ON temporal_dispatch_records
    FOR EACH ROW EXECUTE FUNCTION gridcrew_evaluation_intent_source();

CREATE FUNCTION gridcrew_evaluation_intent_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.kind='evaluation' THEN
        IF TG_OP='DELETE' THEN RAISE EXCEPTION 'evaluation command history is append-only'; END IF;
        IF ROW(NEW.id,NEW.tenant_id,NEW.kind,NEW.target_id,NEW.command_id,NEW.payload,
            NEW.payload_hash,NEW.actor_id,NEW.expires_at,NEW.created_at) IS DISTINCT FROM
           ROW(OLD.id,OLD.tenant_id,OLD.kind,OLD.target_id,OLD.command_id,OLD.payload,
            OLD.payload_hash,OLD.actor_id,OLD.expires_at,OLD.created_at) THEN
            RAISE EXCEPTION 'evaluation command identity is immutable';
        END IF;
        IF OLD.acknowledged_run_id IS NOT NULL AND NEW.acknowledged_run_id IS DISTINCT FROM
           OLD.acknowledged_run_id THEN
            RAISE EXCEPTION 'evaluation native start receipt is immutable';
        END IF;
    ELSIF TG_OP='UPDATE' AND NEW.kind='evaluation' THEN
        RAISE EXCEPTION 'another transport command cannot become evaluation';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER evaluation_intent_immutable BEFORE UPDATE OR DELETE ON temporal_dispatch_records
    FOR EACH ROW EXECUTE FUNCTION gridcrew_evaluation_intent_immutable();

CREATE FUNCTION gridcrew_evaluation_run_intent() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT count(*) FROM temporal_dispatch_records WHERE tenant_id=NEW.tenant_id AND
        target_id=NEW.id AND actor_id=NEW.requested_by AND kind='evaluation')<>1 THEN
        RAISE EXCEPTION 'new evaluation Run requires one original native start intent';
    END IF;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER evaluation_run_native_intent AFTER INSERT ON evaluation_runs
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION gridcrew_evaluation_run_intent();
"""

DOWNGRADE_DDL = r"""
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM temporal_dispatch_records WHERE kind='evaluation') THEN
        RAISE EXCEPTION 'evaluation command history exists; use a forward repair';
    END IF;
END $$;
DROP TRIGGER evaluation_run_native_intent ON evaluation_runs;
DROP FUNCTION gridcrew_evaluation_run_intent();
DROP TRIGGER evaluation_intent_immutable ON temporal_dispatch_records;
DROP FUNCTION gridcrew_evaluation_intent_immutable();
DROP TRIGGER evaluation_intent_source ON temporal_dispatch_records;
DROP FUNCTION gridcrew_evaluation_intent_source();
DROP INDEX uq_temporal_evaluation_run;
ALTER TABLE temporal_dispatch_records DROP CONSTRAINT ck_temporal_dispatch_kind;
ALTER TABLE temporal_dispatch_records ADD CONSTRAINT ck_temporal_dispatch_kind
    CHECK (kind IN ('start','update','signal','schedule_control'));
"""


def _execute(ddl: str) -> None:
    if context.is_offline_mode():
        op.execute(ddl)
    else:

        async def run(connection: Any) -> None:
            await connection.execute(ddl)

        op.get_bind().connection.run_async(run)


def upgrade() -> None:
    _execute(DDL)


def downgrade() -> None:
    _execute(DOWNGRADE_DDL)
