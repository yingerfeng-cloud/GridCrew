"""Open existing bounded workspace configuration with original atomic history sources."""

from typing import Any

from alembic import context, op

revision = "0048_m3_workspace_activation"
down_revision = "0047_m3_employee_publication"
branch_labels = None
depends_on = None

DDL = r"""
ALTER TABLE employee_activation_events ADD CONSTRAINT fk_activation_event_mapping
    FOREIGN KEY (tenant_id,employee_id,workspace_id)
    REFERENCES employee_workspace_activations(tenant_id,employee_id,workspace_id)
    DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE employee_activation_events ADD CONSTRAINT fk_activation_event_actor_scope
    FOREIGN KEY (tenant_id,actor_id) REFERENCES tenant_memberships(tenant_id,principal_id);
ALTER TABLE employee_activation_events ADD CONSTRAINT ck_activation_event_request
    CHECK (request_hash ~ '^[0-9a-f]{64}$');
ALTER TABLE employee_release_revocations ADD CONSTRAINT fk_release_revocation_actor_scope
    FOREIGN KEY (tenant_id,revoked_by) REFERENCES tenant_memberships(tenant_id,principal_id);
ALTER TABLE employee_release_revocations ADD CONSTRAINT ck_release_revocation_request
    CHECK (request_hash ~ '^[0-9a-f]{64}$');
ALTER TABLE employee_release_revocations ADD CONSTRAINT ck_release_revocation_reason
    CHECK (length(reason) BETWEEN 1 AND 512 AND reason=btrim(reason));

CREATE FUNCTION gridcrew_activation_transition() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE e digital_employees%ROWTYPE;
BEGIN
    SELECT * INTO e FROM digital_employees WHERE tenant_id=NEW.tenant_id
        AND id=NEW.employee_id FOR UPDATE;
    IF e.id IS NULL OR (TG_OP='INSERT' AND NEW.revision<>1)
       OR (TG_OP='UPDATE' AND NEW.revision<>OLD.revision+1) THEN
        RAISE EXCEPTION 'activation requires its original employee and next revision';
    END IF;
    IF TG_OP='INSERT' AND (SELECT count(*) FROM employee_workspace_activations
        WHERE tenant_id=NEW.tenant_id AND employee_id=NEW.employee_id)>=100 THEN
        RAISE EXCEPTION 'employee workspace configuration exceeds its bounded inventory';
    END IF;
    IF NEW.enabled AND (e.status<>'active' OR NOT EXISTS (
        SELECT 1 FROM workspace_memberships m JOIN principals p ON p.id=m.principal_id
        JOIN tenant_memberships tm ON tm.tenant_id=m.tenant_id
            AND tm.principal_id=m.principal_id
        WHERE m.tenant_id=NEW.tenant_id AND m.workspace_id=NEW.workspace_id
            AND m.principal_id=e.principal_id AND m.status='active'
            AND p.status='active' AND tm.status='active')) THEN
        RAISE EXCEPTION 'activation cannot restore disabled identity or removed membership';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER activation_transition BEFORE INSERT OR UPDATE ON employee_workspace_activations
    FOR EACH ROW EXECUTE FUNCTION gridcrew_activation_transition();

CREATE FUNCTION gridcrew_activation_atomic() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE h employee_activation_events%ROWTYPE; b outbox_events%ROWTYPE; t jsonb;
    employee_revision integer; before_ok boolean; employee_state text; default_release uuid;
BEGIN
    SELECT * INTO h FROM employee_activation_events WHERE tenant_id=NEW.tenant_id
        AND employee_id=NEW.employee_id AND workspace_id=NEW.workspace_id
        AND revision=NEW.revision;
    SELECT * INTO b FROM outbox_events WHERE tenant_id=NEW.tenant_id
        AND idempotency_key='employee-activation:'||h.operation_id::text;
    SELECT version,status,active_release_id
        INTO employee_revision,employee_state,default_release FROM digital_employees
        WHERE tenant_id=NEW.tenant_id AND id=NEW.employee_id;
    SELECT item INTO t FROM jsonb_array_elements(b.payload#>'{result,transitions}') item
        WHERE item#>>'{after,workspace_id}'=NEW.workspace_id::text;
    before_ok := t->'before'='null'::jsonb AND h.previous_release_id IS NULL;
    IF TG_OP='UPDATE' THEN
        before_ok := t#>>'{before,tenant_id}'=OLD.tenant_id::text
            AND t#>>'{before,employee_id}'=OLD.employee_id::text
            AND t#>>'{before,workspace_id}'=OLD.workspace_id::text
            AND t#>>'{before,organization_id}'=OLD.organization_id::text
            AND t#>>'{before,release_id}'=OLD.release_id::text
            AND (t#>>'{before,revision}')::integer=OLD.revision
            AND (t#>>'{before,enabled}')::boolean=OLD.enabled
            AND t#>>'{before,updated_by}'=OLD.updated_by::text
            AND (t#>>'{before,updated_at}')::timestamptz=OLD.updated_at
            AND h.previous_release_id=OLD.release_id;
    END IF;
    IF h.id IS NULL OR b.event_id IS NULL OR t IS NULL OR before_ok IS DISTINCT FROM TRUE
       OR b.aggregate_type<>'employee_activation_operation' OR b.aggregate_id<>h.operation_id
       OR b.actor_id<>NEW.updated_by OR h.actor_id<>NEW.updated_by
       OR h.release_id IS DISTINCT FROM NEW.release_id
       OR h.request_hash IS DISTINCT FROM b.payload->>'request_digest'
       OR b.payload#>>'{result,operation_id}' IS DISTINCT FROM h.operation_id::text
       OR b.payload#>>'{result,employee_id}' IS DISTINCT FROM NEW.employee_id::text
       OR b.payload#>>'{result,tenant_id}' IS DISTINCT FROM NEW.tenant_id::text
       OR b.payload#>>'{result,actor_id}' IS DISTINCT FROM NEW.updated_by::text
       OR b.payload#>>'{result,action}' IS DISTINCT FROM h.action
       OR (b.payload#>>'{result,employee_version}')::integer IS DISTINCT FROM employee_revision
       OR b.payload#>>'{result,request_checksum}' IS DISTINCT FROM h.request_hash
       OR b.payload#>>'{result,employee_status}' IS DISTINCT FROM employee_state
       OR b.payload#>>'{result,default_release_id}' IS DISTINCT FROM default_release::text
       OR t#>>'{after,release_id}' IS DISTINCT FROM NEW.release_id::text
       OR t#>>'{after,tenant_id}' IS DISTINCT FROM NEW.tenant_id::text
       OR t#>>'{after,employee_id}' IS DISTINCT FROM NEW.employee_id::text
       OR t#>>'{after,organization_id}' IS DISTINCT FROM NEW.organization_id::text
       OR (t#>>'{after,revision}')::integer IS DISTINCT FROM NEW.revision
       OR (t#>>'{after,enabled}')::boolean IS DISTINCT FROM NEW.enabled
       OR t#>>'{after,updated_by}' IS DISTINCT FROM NEW.updated_by::text
       OR (t#>>'{after,updated_at}')::timestamptz IS DISTINCT FROM NEW.updated_at
       OR (h.action='disable' AND NEW.enabled)
       OR (h.action<>'disable' AND NOT NEW.enabled)
       OR (h.action<>'disable' AND b.payload#>>'{result,release_id}'
            IS DISTINCT FROM NEW.release_id::text)
       OR (h.action='disable' AND (b.payload#>>'{result,stop_employee}')::boolean
            AND employee_state<>'disabled')
       OR NOT EXISTS (SELECT 1 FROM audit_events a WHERE a.tenant_id=NEW.tenant_id
            AND a.object_type='employee_activation_operation' AND a.object_id=h.operation_id
            AND a.actor_id=h.actor_id AND a.after_summary=b.payload->'result') THEN
        RAISE EXCEPTION 'activation, original event, audit and Outbox must commit atomically';
    END IF;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER activation_atomic_receipt AFTER INSERT OR UPDATE
    ON employee_workspace_activations DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION gridcrew_activation_atomic();

CREATE FUNCTION gridcrew_activation_event_source() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM employee_workspace_activations s
        WHERE s.tenant_id=NEW.tenant_id AND s.employee_id=NEW.employee_id
            AND s.workspace_id=NEW.workspace_id AND s.revision=NEW.revision
            AND s.release_id=NEW.release_id AND s.updated_by=NEW.actor_id
            AND s.updated_at=NEW.occurred_at) THEN
        RAISE EXCEPTION 'activation event requires its exact atomic mapping';
    END IF;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER activation_event_source AFTER INSERT ON employee_activation_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION gridcrew_activation_event_source();

CREATE FUNCTION gridcrew_revocation_atomic() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v employee_release_revocations%ROWTYPE; r employee_releases%ROWTYPE;
    b outbox_events%ROWTYPE;
BEGIN
    IF TG_TABLE_NAME='employee_releases' THEN
        SELECT * INTO r FROM employee_releases WHERE tenant_id=NEW.tenant_id AND id=NEW.id;
    ELSE
        SELECT * INTO r FROM employee_releases WHERE tenant_id=NEW.tenant_id
            AND id=NEW.release_id;
    END IF;
    SELECT * INTO v FROM employee_release_revocations WHERE tenant_id=r.tenant_id
        AND release_id=r.id;
    SELECT * INTO b FROM outbox_events WHERE tenant_id=r.tenant_id
        AND idempotency_key='employee-activation:'||v.operation_id::text;
    IF r.source_kind<>'assembly' OR r.status<>'revoked' OR v.id IS NULL OR b.event_id IS NULL
       OR v.employee_id<>r.digital_employee_id OR v.revoked_by<>r.revoked_by
       OR v.revoked_at<>r.revoked_at OR v.reason<>r.revoke_reason
       OR b.aggregate_type<>'employee_activation_operation' OR b.aggregate_id<>v.operation_id
       OR b.actor_id<>v.revoked_by OR b.payload#>>'{result,action}' IS DISTINCT FROM 'revoke'
       OR b.payload#>>'{result,release_id}' IS DISTINCT FROM r.id::text
       OR b.payload#>>'{result,revocation_id}' IS DISTINCT FROM v.id::text
       OR b.payload#>>'{result,employee_id}' IS DISTINCT FROM r.digital_employee_id::text
       OR b.payload#>>'{result,tenant_id}' IS DISTINCT FROM r.tenant_id::text
       OR b.payload#>>'{result,actor_id}' IS DISTINCT FROM v.revoked_by::text
       OR b.payload#>>'{result,operation_id}' IS DISTINCT FROM v.operation_id::text
       OR b.payload#>>'{result,request_checksum}' IS DISTINCT FROM v.request_hash
       OR b.payload->>'request_digest' IS DISTINCT FROM v.request_hash
       OR NOT EXISTS (SELECT 1 FROM audit_events a WHERE a.tenant_id=r.tenant_id
            AND a.object_type='employee_activation_operation' AND a.object_id=v.operation_id
            AND a.actor_id=v.revoked_by AND a.action='employee_release:revoke'
            AND a.after_summary=b.payload->'result' AND a.reason=v.reason) THEN
        RAISE EXCEPTION 'revocation status, original fact, audit and Outbox must be atomic';
    END IF;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER release_revocation_source AFTER INSERT ON employee_release_revocations
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION gridcrew_revocation_atomic();
CREATE CONSTRAINT TRIGGER assembly_revocation_source AFTER UPDATE ON employee_releases
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (NEW.source_kind='assembly' AND NEW.status='revoked' AND OLD.status<>'revoked')
    EXECUTE FUNCTION gridcrew_revocation_atomic();
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gridcrew') THEN
        GRANT INSERT,UPDATE ON employee_workspace_activations TO gridcrew;
        GRANT INSERT ON employee_activation_events TO gridcrew;
        REVOKE DELETE ON employee_workspace_activations FROM gridcrew;
        REVOKE UPDATE,DELETE ON employee_activation_events,employee_release_revocations
            FROM gridcrew;
    END IF;
END $$;
"""

DOWNGRADE_DDL = r"""
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM employee_workspace_activations)
       OR EXISTS (SELECT 1 FROM employee_activation_events)
       OR EXISTS (SELECT 1 FROM employee_release_revocations)
       OR EXISTS (SELECT 1 FROM outbox_events
            WHERE aggregate_type='employee_activation_operation')
       OR EXISTS (SELECT 1 FROM audit_events
            WHERE object_type='employee_activation_operation') THEN
        RAISE EXCEPTION 'employee configuration history exists; use a forward repair';
    END IF;
END $$;
DROP TRIGGER assembly_revocation_source ON employee_releases;
DROP TRIGGER release_revocation_source ON employee_release_revocations;
DROP FUNCTION gridcrew_revocation_atomic();
DROP TRIGGER activation_event_source ON employee_activation_events;
DROP FUNCTION gridcrew_activation_event_source();
DROP TRIGGER activation_atomic_receipt ON employee_workspace_activations;
DROP FUNCTION gridcrew_activation_atomic();
DROP TRIGGER activation_transition ON employee_workspace_activations;
DROP FUNCTION gridcrew_activation_transition();
ALTER TABLE employee_activation_events DROP CONSTRAINT ck_activation_event_request;
ALTER TABLE employee_activation_events DROP CONSTRAINT fk_activation_event_actor_scope;
ALTER TABLE employee_activation_events DROP CONSTRAINT fk_activation_event_mapping;
ALTER TABLE employee_release_revocations DROP CONSTRAINT ck_release_revocation_reason;
ALTER TABLE employee_release_revocations DROP CONSTRAINT ck_release_revocation_request;
ALTER TABLE employee_release_revocations DROP CONSTRAINT fk_release_revocation_actor_scope;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gridcrew') THEN
        REVOKE INSERT,UPDATE ON employee_workspace_activations FROM gridcrew;
        REVOKE INSERT ON employee_activation_events FROM gridcrew;
    END IF;
END $$;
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
