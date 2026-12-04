"""Freeze each formal Schedule revision against its original publication/activation."""

from typing import Any

from alembic import context, op

revision = "0050_m3_formal_schedule_pin"
down_revision = "0049_m3_formal_task_binding"
branch_labels = None
depends_on = None

DDL = r"""
CREATE TABLE formal_schedule_revision_bindings (
    tenant_id UUID NOT NULL, schedule_id UUID NOT NULL, revision INTEGER NOT NULL,
    employee_id UUID NOT NULL, workspace_id UUID NOT NULL, release_id UUID NOT NULL,
    activation_revision INTEGER NOT NULL, service_principal_id UUID NOT NULL,
    request_checksum VARCHAR(64) NOT NULL, document JSONB NOT NULL,
    checksum VARCHAR(64) NOT NULL, created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id,schedule_id,revision),
    CONSTRAINT fk_formal_schedule_revision FOREIGN KEY (tenant_id,schedule_id,revision)
        REFERENCES schedule_revisions(tenant_id,schedule_id,revision),
    CONSTRAINT fk_formal_schedule_publication FOREIGN KEY (tenant_id,employee_id,release_id)
        REFERENCES employee_release_publications(tenant_id,employee_id,release_id),
    CONSTRAINT fk_formal_schedule_activation
        FOREIGN KEY (tenant_id,employee_id,workspace_id,activation_revision)
        REFERENCES employee_activation_events(tenant_id,employee_id,workspace_id,revision),
    CONSTRAINT ck_formal_schedule_revisions CHECK (revision>=1 AND activation_revision>=1),
    CONSTRAINT ck_formal_schedule_hashes CHECK (
        checksum ~ '^[0-9a-f]{64}$' AND request_checksum ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_formal_schedule_document CHECK (
        jsonb_typeof(document)='object' AND octet_length(document::text)<=65536)
);
CREATE TRIGGER formal_schedule_revision_immutable
    BEFORE UPDATE OR DELETE ON formal_schedule_revision_bindings
    FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

CREATE FUNCTION gridcrew_formal_schedule_revision_graph() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE b schedule_bindings%ROWTYPE; v schedule_revisions%ROWTYPE;
    pin formal_schedule_revision_bindings%ROWTYPE; r employee_releases%ROWTYPE;
    e digital_employees%ROWTYPE; h employee_activation_events%ROWTYPE;
    p employee_release_publications%ROWTYPE; td temporal_dispatch_records%ROWTYPE;
    o outbox_events%ROWTYPE; q jsonb; d jsonb; ref jsonb;
    tenant uuid; identity uuid; rev integer; is_new_pin boolean;
BEGIN
    tenant:=NEW.tenant_id;
    IF TG_TABLE_NAME='schedule_bindings' THEN
        IF TG_OP='UPDATE' THEN
            IF NEW.current_revision=OLD.current_revision
               AND NEW.employee_release_id=OLD.employee_release_id THEN RETURN NEW; END IF;
        END IF;
        identity:=NEW.id; rev:=NEW.current_revision;
    ELSE identity:=NEW.schedule_id; rev:=NEW.revision; END IF;
    SELECT * INTO b FROM schedule_bindings WHERE tenant_id=tenant AND id=identity;
    SELECT * INTO v FROM schedule_revisions
        WHERE tenant_id=tenant AND schedule_id=identity AND revision=rev;
    SELECT * INTO pin FROM formal_schedule_revision_bindings
        WHERE tenant_id=tenant AND schedule_id=identity AND revision=rev;
    IF pin.schedule_id IS NULL THEN
        IF v.input_manifest->>'schema_version'='2' OR EXISTS (
            SELECT 1 FROM employee_releases WHERE tenant_id=tenant
            AND id=b.employee_release_id AND source_kind='assembly') THEN
            RAISE EXCEPTION 'formal Schedule requires its exact original revision binding';
        END IF;
        RETURN NEW;
    END IF;
    d:=pin.document; q:=d->'request';
    SELECT * INTO e FROM digital_employees WHERE tenant_id=tenant AND id=pin.employee_id;
    SELECT * INTO r FROM employee_releases WHERE tenant_id=tenant AND id=pin.release_id;
    SELECT * INTO h FROM employee_activation_events WHERE tenant_id=tenant
        AND employee_id=pin.employee_id AND workspace_id=pin.workspace_id
        AND revision=pin.activation_revision;
    SELECT * INTO p FROM employee_release_publications WHERE tenant_id=tenant
        AND employee_id=pin.employee_id AND release_id=pin.release_id;
    SELECT * INTO td FROM temporal_dispatch_records WHERE tenant_id=tenant
        AND kind='schedule_control' AND target_id=identity
        AND command_id=(d->>'command_id')::uuid;
    SELECT * INTO o FROM outbox_events WHERE tenant_id=tenant
        AND aggregate_type='schedule_binding' AND aggregate_id=identity
        AND payload#>>'{result,formal_revision_checksum}'=pin.checksum;
    is_new_pin:=TG_TABLE_NAME<>'schedule_bindings';
    IF b.id IS NULL OR v.schedule_id IS NULL OR e.id IS NULL OR r.id IS NULL
       OR d->>'schema_version' IS DISTINCT FROM '1'
       OR q->>'schema_version' IS DISTINCT FROM '2'
       OR v.input_manifest->>'schema_version' IS DISTINCT FROM '2'
       OR v.input_manifest->'task' IS DISTINCT FROM q
       OR d->>'schedule_id' IS DISTINCT FROM identity::text
       OR (d->>'revision')::integer IS DISTINCT FROM rev
       OR d#>>'{scope,tenant_id}' IS DISTINCT FROM tenant::text
       OR d#>>'{scope,organization_id}' IS DISTINCT FROM b.organization_id::text
       OR d#>>'{scope,workspace_id}' IS DISTINCT FROM b.workspace_id::text
       OR pin.workspace_id<>b.workspace_id OR pin.service_principal_id<>b.service_principal_id
       OR d->>'service_principal_id' IS DISTINCT FROM b.service_principal_id::text
       OR d->>'employee_id' IS DISTINCT FROM e.id::text
       OR q->>'employee_id' IS DISTINCT FROM e.id::text
       OR q->>'workspace_id' IS DISTINCT FROM b.workspace_id::text
       OR q->>'business_key' IS DISTINCT FROM b.business_key
       OR q->>'employee_release_id' IS DISTINCT FROM r.id::text
       OR (q->>'activation_revision')::integer IS DISTINCT FROM pin.activation_revision
       OR q->>'release_checksum' IS DISTINCT FROM r.checksum
       OR d->>'request_checksum' IS DISTINCT FROM pin.request_checksum
       OR d->'spec' IS DISTINCT FROM v.spec
       OR (d->>'created_at')::timestamptz IS DISTINCT FROM pin.created_at
       OR v.created_at IS DISTINCT FROM pin.created_at
       OR d->>'requested_by' IS DISTINCT FROM v.created_by::text
       OR r.source_kind<>'assembly' OR r.digital_employee_id<>e.id
       OR d->>'execution_principal_id' IS DISTINCT FROM e.principal_id::text
       OR d->>'owner_principal_id' IS DISTINCT FROM e.owner_principal_id::text
       OR (d->>'release_version')::integer IS DISTINCT FROM r.release_version
       OR d->>'dependency_checksum' IS DISTINCT FROM r.dependency_checksum
       OR h.id IS NULL OR h.release_id IS DISTINCT FROM r.id
       OR h.action NOT IN ('activate','rollout','rollback') OR h.occurred_at>pin.created_at
       OR d->>'activation_event_id' IS DISTINCT FROM h.id::text
       OR d->>'activation_operation_id' IS DISTINCT FROM h.operation_id::text
       OR p.id IS NULL OR d->>'publication_id' IS DISTINCT FROM p.id::text
       OR p.candidate_checksum<>r.checksum OR p.dependency_checksum<>r.dependency_checksum
       OR (b.current_revision=rev AND b.employee_release_id<>r.id)
       OR (d->>'operation'='create' AND (rev<>1 OR d->>'expected_version' IS NOT NULL))
       OR (d->>'operation'='revise' AND
            (rev<=1 OR (d->>'expected_version')::integer IS NULL))
       OR d->>'operation' NOT IN ('create','revise')
       OR v.input_manifest->>'goal' IS DISTINCT FROM q->>'goal'
       OR v.input_manifest->>'risk_level' IS DISTINCT FROM q->>'risk_level'
       OR v.input_manifest->>'artifact_id' IS DISTINCT FROM q#>>'{goal_input,artifact_id}'
       OR v.input_manifest->>'artifact_version'
            IS DISTINCT FROM q#>>'{goal_input,artifact_version}'
       OR v.input_manifest->>'expected_checksum' IS DISTINCT FROM q#>>'{goal_input,checksum}'
       OR v.input_manifest->'require_approval' IS DISTINCT FROM q->'require_approval'
       OR v.input_manifest->>'approver_principal_id' IS DISTINCT FROM q->>'approver_principal_id'
       OR v.input_manifest->>'escalation_principal_id'
            IS DISTINCT FROM q->>'escalation_principal_id'
       OR (q->>'risk_level' IN ('high','critical')
            AND q->>'require_approval' IS DISTINCT FROM 'true')
       OR td.id IS NULL OR td.actor_id<>v.created_by
       OR td.payload->>'formal_revision_checksum' IS DISTINCT FROM pin.checksum
       OR td.payload->'task_template' IS DISTINCT FROM v.input_manifest
       OR td.payload->'spec' IS DISTINCT FROM v.spec
       OR td.payload->>'input_digest' IS DISTINCT FROM v.input_digest
       OR td.payload->>'operation' IS DISTINCT FROM d->>'operation'
       OR td.payload->>'workflow_input_version' IS DISTINCT FROM '2'
       OR td.payload->>'tenant_id' IS DISTINCT FROM tenant::text
       OR td.payload->>'schedule_id' IS DISTINCT FROM identity::text
       OR td.payload->>'service_principal_id' IS DISTINCT FROM b.service_principal_id::text
       OR o.event_id IS NULL OR o.actor_id<>v.created_by
       OR o.payload->>'request_digest' IS DISTINCT FROM pin.request_checksum
       OR (SELECT count(*) FROM outbox_events WHERE tenant_id=tenant
            AND aggregate_type='schedule_binding' AND aggregate_id=identity
            AND payload#>>'{result,formal_revision_checksum}'=pin.checksum)<>1
       OR NOT EXISTS (SELECT 1 FROM audit_events au WHERE au.tenant_id=tenant
            AND au.object_type='schedule_binding' AND au.object_id=identity
            AND au.action='schedule:manage' AND au.actor_id=v.created_by
            AND au.reason=q->>'reason' AND au.after_summary=o.payload->'result') THEN
        RAISE EXCEPTION 'formal Schedule revision has inconsistent publication/control/audit';
    END IF;
    IF is_new_pin AND (
        e.status<>'active' OR r.status<>'executable'
        OR (d->>'employee_version')::integer IS DISTINCT FROM e.version
        OR NOT EXISTS (SELECT 1 FROM employee_workspace_activations a
            WHERE a.tenant_id=tenant AND a.employee_id=e.id AND a.workspace_id=b.workspace_id
            AND a.enabled AND a.release_id=r.id AND a.revision=pin.activation_revision)
        OR NOT EXISTS (SELECT 1 FROM service_identities si
            JOIN principals sp ON sp.id=si.principal_id
            JOIN tenant_memberships tm ON tm.tenant_id=si.tenant_id AND tm.principal_id=sp.id
            JOIN workspace_memberships wm ON wm.tenant_id=si.tenant_id AND wm.principal_id=sp.id
            WHERE si.tenant_id=tenant AND si.principal_id=b.service_principal_id
            AND si.status='active' AND sp.status='active' AND sp.actor_type='service'
            AND tm.status='active' AND wm.status='active' AND wm.workspace_id=b.workspace_id)
        OR NOT EXISTS (SELECT 1 FROM principals ep
            JOIN tenant_memberships tm ON tm.principal_id=ep.id AND tm.tenant_id=tenant
            JOIN workspace_memberships wm ON wm.principal_id=ep.id AND wm.tenant_id=tenant
            JOIN workspaces w ON w.id=wm.workspace_id AND w.tenant_id=tenant
            JOIN positions pos ON pos.id=e.position_id AND pos.tenant_id=tenant
            JOIN organizations org ON org.id=w.organization_id AND org.tenant_id=tenant
            JOIN tenants ten ON ten.id=tenant
            WHERE ep.id=e.principal_id AND ep.actor_type='digital_employee'
            AND ep.status='active' AND tm.status='active' AND wm.status='active'
            AND wm.workspace_id=b.workspace_id AND w.status='active'
            AND w.organization_id=b.organization_id AND pos.organization_id=b.organization_id
            AND pos.status='active' AND org.status='active' AND ten.status='active')
        OR NOT EXISTS (SELECT 1 FROM principals own JOIN tenant_memberships tm
            ON tm.principal_id=own.id AND tm.tenant_id=tenant
            WHERE own.id=e.owner_principal_id AND own.actor_type='human'
            AND own.status='active' AND tm.status='active')
        OR EXISTS (SELECT 1 FROM employee_evaluation_contexts
            WHERE tenant_id=tenant AND workspace_id=b.workspace_id)
    ) THEN
        RAISE EXCEPTION 'formal Schedule selection is no longer currently authorized';
    END IF;
    IF is_new_pin THEN
        FOR ref IN SELECT q->'goal_input' UNION ALL
            SELECT jsonb_array_elements(q->'sources') LOOP
            IF NOT EXISTS (SELECT 1 FROM artifact_versions av
                JOIN artifacts ar ON ar.tenant_id=av.tenant_id AND ar.id=av.artifact_id
                JOIN workspaces w ON w.tenant_id=ar.tenant_id AND w.id=ar.workspace_id
                WHERE av.tenant_id=tenant AND av.artifact_id=(ref->>'artifact_id')::uuid
                AND av.version=(ref->>'artifact_version')::integer AND av.checksum=ref->>'checksum'
                AND ar.workspace_id=b.workspace_id AND w.organization_id=b.organization_id
                AND ar.status='active' AND av.storage_status='available'
                AND av.scan_status IN ('not_scanned','clean')) THEN
                RAISE EXCEPTION 'formal Schedule fixed input is not its actual scoped version';
            END IF;
        END LOOP;
    END IF;
    IF TG_TABLE_NAME='schedule_bindings' AND TG_OP='UPDATE'
       AND td.status<>'acknowledged' THEN
        RAISE EXCEPTION 'formal Schedule revision cannot advance before native acknowledgement';
    END IF;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER formal_schedule_pin_graph AFTER INSERT
    ON formal_schedule_revision_bindings DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION gridcrew_formal_schedule_revision_graph();
CREATE CONSTRAINT TRIGGER formal_schedule_revision_requires_pin AFTER INSERT
    ON schedule_revisions DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (NEW.input_manifest->>'schema_version'='2')
    EXECUTE FUNCTION gridcrew_formal_schedule_revision_graph();
CREATE CONSTRAINT TRIGGER formal_schedule_current_revision AFTER INSERT OR UPDATE
    ON schedule_bindings DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION gridcrew_formal_schedule_revision_graph();
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gridcrew') THEN
        REVOKE UPDATE,DELETE ON formal_schedule_revision_bindings FROM gridcrew;
        GRANT SELECT,INSERT ON formal_schedule_revision_bindings TO gridcrew;
    END IF;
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
        IF EXISTS (SELECT 1 FROM formal_schedule_revision_bindings) OR EXISTS
            (SELECT 1 FROM schedule_revisions WHERE input_manifest->>'schema_version'='2') THEN
            RAISE EXCEPTION 'formal Schedule history prevents destructive downgrade';
        END IF;
    END $$;
    DROP TRIGGER formal_schedule_current_revision ON schedule_bindings;
    DROP TRIGGER formal_schedule_revision_requires_pin ON schedule_revisions;
    DROP TABLE formal_schedule_revision_bindings;
    DROP FUNCTION gridcrew_formal_schedule_revision_graph();
    """)
