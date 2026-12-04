"""Pin formal Tasks to their original workspace activation and atomic funding/start facts."""

from typing import Any

from alembic import context, op

revision = "0049_m3_formal_task_binding"
down_revision = "0048_m3_workspace_activation"
branch_labels = None
depends_on = None

DDL = r"""
CREATE TABLE formal_task_bindings (
    tenant_id UUID NOT NULL, task_id UUID NOT NULL, employee_id UUID NOT NULL,
    workspace_id UUID NOT NULL, release_id UUID NOT NULL, activation_revision INTEGER NOT NULL,
    round_account_id UUID NOT NULL, request_checksum VARCHAR(64) NOT NULL,
    document JSONB NOT NULL, checksum VARCHAR(64) NOT NULL, created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id,task_id),
    CONSTRAINT fk_formal_task_binding_task FOREIGN KEY (tenant_id,task_id)
        REFERENCES tasks(tenant_id,id),
    CONSTRAINT fk_formal_task_binding_publication FOREIGN KEY (tenant_id,employee_id,release_id)
        REFERENCES employee_release_publications(tenant_id,employee_id,release_id),
    CONSTRAINT fk_formal_task_binding_activation
        FOREIGN KEY (tenant_id,employee_id,workspace_id,activation_revision)
        REFERENCES employee_activation_events(tenant_id,employee_id,workspace_id,revision),
    CONSTRAINT fk_formal_task_binding_round FOREIGN KEY (tenant_id,round_account_id)
        REFERENCES model_budget_accounts(tenant_id,id),
    CONSTRAINT ck_formal_task_binding_hashes CHECK (
        checksum ~ '^[0-9a-f]{64}$' AND request_checksum ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_formal_task_binding_revision CHECK (activation_revision>=1),
    CONSTRAINT ck_formal_task_binding_document CHECK (
        jsonb_typeof(document)='object' AND octet_length(document::text)<=65536)
);
CREATE TRIGGER formal_task_binding_immutable BEFORE UPDATE OR DELETE ON formal_task_bindings
    FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

CREATE FUNCTION gridcrew_formal_task_graph() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE b formal_task_bindings%ROWTYPE; t tasks%ROWTYPE; e digital_employees%ROWTYPE;
    r employee_releases%ROWTYPE; h employee_activation_events%ROWTYPE;
    p employee_release_publications%ROWTYPE; a employee_workspace_activations%ROWTYPE;
    o outbox_events%ROWTYPE; d jsonb; q jsonb; ref jsonb; expected_role text;
    tenant uuid; identity uuid; count_inputs integer:=0;
BEGIN
    tenant:=NEW.tenant_id;
    IF TG_TABLE_NAME='tasks' THEN identity:=NEW.id; ELSE identity:=NEW.task_id; END IF;
    SELECT * INTO t FROM tasks WHERE tenant_id=tenant AND id=identity;
    SELECT * INTO b FROM formal_task_bindings WHERE tenant_id=tenant AND task_id=identity;
    IF t.id IS NULL OR b.task_id IS NULL THEN
        RAISE EXCEPTION 'formal Task requires its original atomic workspace binding';
    END IF;
    d:=b.document; q:=d->'request';
    SELECT * INTO e FROM digital_employees WHERE tenant_id=tenant AND id=b.employee_id;
    SELECT * INTO r FROM employee_releases WHERE tenant_id=tenant AND id=b.release_id;
    SELECT * INTO h FROM employee_activation_events WHERE tenant_id=tenant
        AND employee_id=b.employee_id AND workspace_id=b.workspace_id
        AND revision=b.activation_revision;
    SELECT * INTO p FROM employee_release_publications WHERE tenant_id=tenant
        AND employee_id=b.employee_id AND release_id=b.release_id;
    SELECT * INTO a FROM employee_workspace_activations WHERE tenant_id=tenant
        AND employee_id=b.employee_id AND workspace_id=b.workspace_id;
    SELECT * INTO o FROM outbox_events WHERE tenant_id=tenant
        AND aggregate_type='task' AND aggregate_id=identity
        AND event_type='gridcrew.task.create.v1';
    IF d->>'schema_version' IS DISTINCT FROM '1' OR q->>'schema_version' IS DISTINCT FROM '2'
       OR t.input_manifest->>'schema_version' IS DISTINCT FROM '2'
       OR t.input_manifest->>'purpose' IS DISTINCT FROM 'formal'
       OR t.input_manifest->>'evaluation_context_id' IS NOT NULL
       OR d->>'task_id' IS DISTINCT FROM identity::text
       OR d#>>'{scope,tenant_id}' IS DISTINCT FROM tenant::text
       OR d#>>'{scope,organization_id}' IS DISTINCT FROM t.organization_id::text
       OR d#>>'{scope,workspace_id}' IS DISTINCT FROM t.workspace_id::text
       OR b.workspace_id<>t.workspace_id OR b.release_id<>t.employee_release_id
       OR d->>'employee_id' IS DISTINCT FROM b.employee_id::text
       OR q->>'employee_id' IS DISTINCT FROM b.employee_id::text
       OR q->>'workspace_id' IS DISTINCT FROM b.workspace_id::text
       OR q->>'employee_release_id' IS DISTINCT FROM b.release_id::text
       OR (q->>'activation_revision')::integer IS DISTINCT FROM b.activation_revision
       OR q->>'business_key' IS DISTINCT FROM t.business_key
       OR q->>'goal' IS DISTINCT FROM t.goal OR q->>'risk_level' IS DISTINCT FROM t.risk_level
       OR d->'input_manifest' IS DISTINCT FROM t.input_manifest
       OR t.input_manifest->'goal_input' IS DISTINCT FROM q->'goal_input'
       OR t.input_manifest->'sources' IS DISTINCT FROM q->'sources'
       OR t.input_manifest->'require_approval' IS DISTINCT FROM q->'require_approval'
       OR t.input_manifest->>'approver_principal_id' IS DISTINCT FROM q->>'approver_principal_id'
       OR t.input_manifest->>'escalation_principal_id'
            IS DISTINCT FROM q->>'escalation_principal_id'
       OR (t.risk_level IN ('high','critical')
           AND t.input_manifest->>'require_approval' IS DISTINCT FROM 'true')
       OR d->>'input_digest' IS DISTINCT FROM t.input_digest
       OR d->>'requested_by' IS DISTINCT FROM t.requester_principal_id::text
       OR d->>'owner_principal_id' IS DISTINCT FROM t.owner_principal_id::text
       OR d->>'request_checksum' IS DISTINCT FROM b.request_checksum
       OR d->>'round_account_id' IS DISTINCT FROM b.round_account_id::text
       OR (d->>'created_at')::timestamptz IS DISTINCT FROM b.created_at
       OR t.created_at IS DISTINCT FROM b.created_at
       OR e.id IS NULL OR e.status<>'active' OR e.owner_principal_id<>t.owner_principal_id
       OR (d->>'employee_version')::integer IS DISTINCT FROM e.version
       OR d->>'execution_principal_id' IS DISTINCT FROM e.principal_id::text
       OR t.input_manifest->>'execution_principal_id' IS DISTINCT FROM e.principal_id::text
       OR t.input_manifest->>'employee_id' IS DISTINCT FROM e.id::text
       OR r.id IS NULL OR r.source_kind<>'assembly' OR r.status<>'executable'
       OR r.digital_employee_id<>e.id
       OR q->>'release_checksum' IS DISTINCT FROM r.checksum
       OR (d->>'release_version')::integer IS DISTINCT FROM r.release_version
       OR d->>'dependency_checksum' IS DISTINCT FROM r.dependency_checksum
       OR h.id IS NULL OR h.release_id IS DISTINCT FROM r.id
       OR h.action NOT IN ('activate','rollout','rollback')
       OR d->>'activation_event_id' IS DISTINCT FROM h.id::text
       OR d->>'activation_operation_id' IS DISTINCT FROM h.operation_id::text
       OR h.occurred_at>b.created_at
       OR a.employee_id IS NULL OR NOT a.enabled OR a.release_id<>r.id
       OR a.revision<>b.activation_revision OR a.organization_id<>t.organization_id
       OR p.id IS NULL OR d->>'publication_id' IS DISTINCT FROM p.id::text
       OR p.candidate_checksum<>r.checksum OR p.dependency_checksum<>r.dependency_checksum
       OR NOT EXISTS (SELECT 1 FROM principals ep
            JOIN tenant_memberships em ON em.principal_id=ep.id AND em.tenant_id=tenant
            JOIN workspace_memberships wm ON wm.principal_id=ep.id AND wm.tenant_id=tenant
            JOIN workspaces w ON (w.tenant_id,w.id)=(wm.tenant_id,wm.workspace_id)
            JOIN positions pos ON pos.tenant_id=tenant AND pos.id=e.position_id
            JOIN organizations org ON org.tenant_id=tenant AND org.id=w.organization_id
            JOIN tenants ten ON ten.id=tenant
            WHERE ep.id=e.principal_id AND ep.actor_type='digital_employee'
            AND ep.status='active' AND em.status='active' AND wm.status='active'
            AND wm.workspace_id=t.workspace_id AND w.status='active'
            AND w.organization_id=t.organization_id AND pos.organization_id=t.organization_id
            AND pos.status='active' AND org.status='active' AND ten.status='active')
       OR NOT EXISTS (SELECT 1 FROM principals own JOIN tenant_memberships om
            ON om.principal_id=own.id AND om.tenant_id=tenant
            WHERE own.id=e.owner_principal_id AND own.actor_type='human'
            AND own.status='active' AND om.status='active')
       OR EXISTS (SELECT 1 FROM employee_evaluation_contexts
            WHERE tenant_id=tenant AND workspace_id=t.workspace_id)
       OR NOT EXISTS (SELECT 1 FROM model_budget_task_bindings mb
            JOIN model_budget_accounts ba ON (ba.tenant_id,ba.id)=(mb.tenant_id,mb.round_account_id)
            WHERE mb.tenant_id=tenant AND mb.task_id=identity
            AND mb.round_account_id=b.round_account_id
            AND mb.created_by=t.requester_principal_id AND mb.created_at=b.created_at
            AND mb.profile_key='m3-acceptance-v1' AND ba.profile_key=mb.profile_key
            AND ba.kind='round' AND ba.bucket_key='formal:'||b.round_account_id::text
            AND ba.limit_amount>0 AND ba.limit_amount<=30)
       OR o.event_id IS NULL OR o.aggregate_type<>'task' OR o.aggregate_id<>identity
       OR (SELECT count(*) FROM outbox_events WHERE tenant_id=tenant
            AND aggregate_type='task' AND aggregate_id=identity
            AND event_type='gridcrew.task.create.v1')<>1
       OR o.aggregate_version<>1 OR o.actor_id<>t.requester_principal_id
       OR o.payload->>'request_digest' IS DISTINCT FROM b.request_checksum
       OR o.payload#>>'{result,formal_binding_checksum}' IS DISTINCT FROM b.checksum
       OR o.payload#>>'{result,input_digest}' IS DISTINCT FROM t.input_digest
       OR NOT EXISTS (SELECT 1 FROM audit_events au WHERE au.tenant_id=tenant
            AND au.object_type='task' AND au.object_id=identity AND au.action='task:create'
            AND au.actor_id=t.requester_principal_id AND au.reason=q->>'reason'
            AND au.after_summary=o.payload->'result') THEN
        RAISE EXCEPTION 'formal Task original selection, funding, audit and Outbox differ';
    END IF;
    FOR ref IN SELECT q->'goal_input' UNION ALL
        SELECT jsonb_array_elements(q->'sources') LOOP
        expected_role:=CASE WHEN ref=q->'goal_input' THEN 'primary' ELSE 'source' END;
        count_inputs:=count_inputs+1;
        IF NOT EXISTS (SELECT 1 FROM task_input_artifacts ti
            JOIN artifact_versions av ON (av.tenant_id,av.artifact_id,av.version)
                =(ti.tenant_id,ti.artifact_id,ti.artifact_version)
            JOIN artifacts ar ON (ar.tenant_id,ar.id)=(av.tenant_id,av.artifact_id)
            JOIN workspaces aw ON (aw.tenant_id,aw.id)=(ar.tenant_id,ar.workspace_id)
            WHERE ti.tenant_id=tenant AND ti.task_id=identity
            AND ti.artifact_id=(ref->>'artifact_id')::uuid
            AND ti.artifact_version=(ref->>'artifact_version')::integer
            AND ti.input_role=expected_role AND av.checksum=ref->>'checksum'
            AND aw.organization_id=t.organization_id AND ar.workspace_id=t.workspace_id
            AND ar.status='active' AND av.storage_status='available'
            AND av.scan_status IN ('not_scanned','clean')) THEN
            RAISE EXCEPTION 'formal Task input differs from its original fixed source';
        END IF;
    END LOOP;
    IF count_inputs<>(SELECT count(*) FROM task_input_artifacts
            WHERE tenant_id=tenant AND task_id=identity)
       OR NOT EXISTS (SELECT 1 FROM temporal_dispatch_records td
            WHERE td.tenant_id=tenant AND td.kind='start' AND td.target_id=identity
            AND td.actor_id=t.requester_principal_id AND td.status='pending'
            AND td.payload->>'task_id'=identity::text
            AND td.payload->>'tenant_id'=tenant::text
            AND td.payload->>'release_id'=r.id::text
            AND td.payload->>'release_checksum'=r.checksum
            AND td.payload->>'input_digest'=t.input_digest
            AND td.payload->>'workflow_type'=r.workflow_type
            AND td.payload->>'workflow_build_id'=r.workflow_build_id
            AND (td.payload->>'workflow_contract_version')::integer=r.workflow_contract_version
            AND td.payload->>'organization_id'=t.organization_id::text
            AND td.payload->>'workspace_id'=t.workspace_id::text) THEN
        RAISE EXCEPTION 'formal Task requires all fixed inputs and original Temporal start intent';
    END IF;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER formal_task_source AFTER INSERT ON formal_task_bindings
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION gridcrew_formal_task_graph();
CREATE CONSTRAINT TRIGGER formal_task_requires_source AFTER INSERT ON tasks
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (NEW.input_manifest->>'schema_version'='2' AND NEW.input_manifest->>'purpose'='formal')
    EXECUTE FUNCTION gridcrew_formal_task_graph();
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gridcrew') THEN
        REVOKE UPDATE,DELETE ON formal_task_bindings FROM gridcrew;
        GRANT SELECT,INSERT ON formal_task_bindings TO gridcrew;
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
        IF EXISTS (SELECT 1 FROM formal_task_bindings) OR EXISTS
            (SELECT 1 FROM tasks WHERE input_manifest->>'schema_version'='2'
             AND input_manifest->>'purpose'='formal') THEN
            RAISE EXCEPTION 'formal Task history prevents destructive downgrade';
        END IF;
    END $$;
    DROP TRIGGER formal_task_requires_source ON tasks;
    DROP TABLE formal_task_bindings;
    DROP FUNCTION gridcrew_formal_task_graph();
    """)
