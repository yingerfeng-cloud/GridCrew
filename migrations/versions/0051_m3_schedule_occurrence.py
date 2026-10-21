"""Bind a formal Schedule native occurrence to the same atomic Task and funds."""

from typing import Any

from alembic import context, op

revision = "0051_m3_schedule_occurrence"
down_revision = "0050_m3_formal_schedule_pin"
branch_labels = None
depends_on = None

# Exact parent Task graph, retained here for an independently reproducible downgrade.
SOURCE_DDL = r"""
CREATE TABLE formal_schedule_occurrence_sources (
    tenant_id UUID NOT NULL, task_id UUID NOT NULL, schedule_id UUID NOT NULL,
    revision INTEGER NOT NULL, occurrence_key VARCHAR(256) NOT NULL,
    origin JSONB NOT NULL, checksum VARCHAR(64) NOT NULL,
    revision_checksum VARCHAR(64) NOT NULL, created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id,task_id),
    CONSTRAINT fk_formal_occurrence_task FOREIGN KEY (tenant_id,task_id)
        REFERENCES tasks(tenant_id,id),
    CONSTRAINT fk_formal_occurrence_revision FOREIGN KEY (tenant_id,schedule_id,revision)
        REFERENCES formal_schedule_revision_bindings(tenant_id,schedule_id,revision),
    CONSTRAINT fk_formal_occurrence_source FOREIGN KEY (tenant_id,schedule_id,occurrence_key)
        REFERENCES schedule_occurrences(tenant_id,schedule_id,occurrence_key),
    CONSTRAINT ck_formal_occurrence_hashes CHECK (
        checksum ~ '^[0-9a-f]{64}$' AND revision_checksum ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_formal_occurrence_origin CHECK (
        jsonb_typeof(origin)='object' AND octet_length(origin::text)<=16384)
);
CREATE TRIGGER formal_schedule_occurrence_immutable
    BEFORE UPDATE OR DELETE ON formal_schedule_occurrence_sources
    FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

CREATE FUNCTION gridcrew_check_formal_schedule_occurrence(tenant uuid, identity uuid)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE s formal_schedule_occurrence_sources%ROWTYPE; t tasks%ROWTYPE;
    b formal_task_bindings%ROWTYPE; cfg formal_schedule_revision_bindings%ROWTYPE;
    occ schedule_occurrences%ROWTYPE; sched schedule_bindings%ROWTYPE;
    ctl temporal_dispatch_records%ROWTYPE; o outbox_events%ROWTYPE;
    d jsonb; q jsonb; original jsonb; digest text;
BEGIN
    SELECT * INTO s FROM formal_schedule_occurrence_sources
        WHERE tenant_id=tenant AND task_id=identity;
    SELECT * INTO t FROM tasks WHERE tenant_id=tenant AND id=identity;
    SELECT * INTO b FROM formal_task_bindings WHERE tenant_id=tenant AND task_id=identity;
    SELECT * INTO cfg FROM formal_schedule_revision_bindings WHERE tenant_id=tenant
        AND schedule_id=s.schedule_id AND revision=s.revision;
    SELECT * INTO occ FROM schedule_occurrences WHERE tenant_id=tenant
        AND schedule_id=s.schedule_id AND occurrence_key=s.occurrence_key;
    SELECT * INTO sched FROM schedule_bindings WHERE tenant_id=tenant AND id=s.schedule_id;
    SELECT * INTO ctl FROM temporal_dispatch_records WHERE tenant_id=tenant
        AND kind='schedule_control' AND target_id=s.schedule_id
        AND command_id=(cfg.document->>'command_id')::uuid;
    SELECT * INTO o FROM outbox_events WHERE tenant_id=tenant
        AND aggregate_type='task' AND aggregate_id=identity
        AND event_type='gridcrew.task.create.v1';
    d:=s.origin; q:=b.document->'request'; original:=cfg.document->'request';
    digest:=encode(sha256(convert_to(tenant::text||':'||s.schedule_id::text||':'||
        s.occurrence_key,'UTF8')),'hex');
    IF s.task_id IS NULL OR t.id IS NULL OR b.task_id IS NULL OR cfg.schedule_id IS NULL
       OR occ.id IS NULL OR sched.id IS NULL OR ctl.id IS NULL OR o.event_id IS NULL
       OR d->>'schema_version' IS DISTINCT FROM '1'
       OR d->>'tenant_id' IS DISTINCT FROM tenant::text
       OR d->>'schedule_id' IS DISTINCT FROM s.schedule_id::text
       OR (d->>'revision')::integer IS DISTINCT FROM s.revision
       OR d->>'occurrence_key' IS DISTINCT FROM s.occurrence_key
       OR s.revision_checksum<>cfg.checksum
       OR occ.task_id<>identity OR occ.created_at<>t.created_at OR s.created_at<>t.created_at
       OR (d->>'scheduled_at')::timestamptz IS DISTINCT FROM occ.scheduled_at
       OR d->>'trigger_kind' IS DISTINCT FROM occ.trigger_kind
       OR d->>'workflow_id' IS DISTINCT FROM occ.workflow_id
       OR d->>'run_id' IS DISTINCT FROM occ.run_id
       OR length(coalesce(occ.workflow_id,''))=0 OR length(coalesce(occ.run_id,''))=0
       OR d->>'native_start_checksum' IS NULL
       OR d->>'native_start_checksum' !~ '^[0-9a-f]{64}$'
       OR t.requester_principal_id<>cfg.service_principal_id
       OR t.workspace_id<>cfg.workspace_id OR t.employee_release_id<>cfg.release_id
       OR b.employee_id<>cfg.employee_id OR b.activation_revision<>cfg.activation_revision
       OR b.document->'scope' IS DISTINCT FROM cfg.document->'scope'
       OR b.document->>'execution_principal_id'
            IS DISTINCT FROM cfg.document->>'execution_principal_id'
       OR b.document->>'owner_principal_id' IS DISTINCT FROM cfg.document->>'owner_principal_id'
       OR b.document->>'publication_id' IS DISTINCT FROM cfg.document->>'publication_id'
       OR b.document->>'activation_event_id' IS DISTINCT FROM cfg.document->>'activation_event_id'
       OR b.document->>'activation_operation_id'
            IS DISTINCT FROM cfg.document->>'activation_operation_id'
       OR (b.document->>'employee_version')::integer
            <(cfg.document->>'employee_version')::integer
       OR (q-'business_key'-'reason') IS DISTINCT FROM (original-'business_key'-'reason')
       OR q->>'reason' IS DISTINCT FROM 'Scheduled employee occurrence'
       OR t.business_key IS DISTINCT FROM
            'schedule-'||replace(s.schedule_id::text,'-','')||'-'||left(digest,32)
       OR o.idempotency_key IS DISTINCT FROM 'schedule-occurrence-'||digest
       OR o.payload#>>'{result,formal_schedule_origin_checksum}' IS DISTINCT FROM s.checksum
       OR ctl.payload->>'formal_revision_checksum' IS DISTINCT FROM cfg.checksum
       OR ctl.payload->>'temporal_schedule_id' IS DISTINCT FROM sched.temporal_schedule_id
       OR NOT EXISTS (SELECT 1 FROM service_identities si
            JOIN principals p ON p.id=si.principal_id
            JOIN tenant_memberships tm ON tm.principal_id=p.id AND tm.tenant_id=tenant
            JOIN workspace_memberships wm ON wm.principal_id=p.id AND wm.tenant_id=tenant
            WHERE si.tenant_id=tenant AND si.principal_id=cfg.service_principal_id
            AND si.status='active' AND p.status='active' AND p.actor_type='service'
            AND tm.status='active' AND wm.status='active' AND wm.workspace_id=t.workspace_id)
       OR (SELECT count(*) FROM outbox_events WHERE tenant_id=tenant
            AND aggregate_type='task' AND aggregate_id=identity
            AND event_type='gridcrew.task.create.v1')<>1 THEN
        RAISE EXCEPTION 'formal Schedule occurrence is not its original native Task source';
    END IF;
    IF occ.trigger_kind='manual' THEN
        IF NOT EXISTS (SELECT 1 FROM temporal_dispatch_records td WHERE td.tenant_id=tenant
            AND td.kind='schedule_control' AND td.target_id=s.schedule_id
            AND td.payload->>'operation'='trigger'
            AND td.command_id::text=substr(s.occurrence_key,8)
            AND (td.payload->>'revision')::integer=s.revision
            AND (td.payload->>'nominal_at')::timestamptz=occ.scheduled_at) THEN
            RAISE EXCEPTION 'formal manual occurrence has no original trigger command';
        END IF;
    ELSIF occ.trigger_kind IN ('scheduled','backfill') THEN
        IF s.occurrence_key IS DISTINCT FROM 'scheduled:'||
            to_char(occ.scheduled_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||
            '+00:00' THEN
            RAISE EXCEPTION 'formal Schedule slot has another canonical occurrence key';
        END IF;
        IF occ.trigger_kind='backfill' AND NOT EXISTS (
            SELECT 1 FROM temporal_dispatch_records td WHERE td.tenant_id=tenant
            AND td.kind='schedule_control' AND td.target_id=s.schedule_id
            AND td.payload->>'operation'='backfill'
            AND (td.payload->>'revision')::integer=s.revision
            AND (td.payload->>'start_at')::timestamptz<=occ.scheduled_at
            AND (td.payload->>'end_at')::timestamptz>=occ.scheduled_at
        ) THEN RAISE EXCEPTION 'formal backfill has no matching original intent'; END IF;
    ELSE RAISE EXCEPTION 'formal Schedule occurrence has an unsupported original trigger'; END IF;
END $$;
CREATE FUNCTION gridcrew_formal_schedule_occurrence_graph() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM gridcrew_check_formal_schedule_occurrence(NEW.tenant_id,NEW.task_id);
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER formal_schedule_occurrence_source AFTER INSERT
    ON formal_schedule_occurrence_sources DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION gridcrew_formal_schedule_occurrence_graph();
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gridcrew') THEN
        REVOKE UPDATE,DELETE ON formal_schedule_occurrence_sources FROM gridcrew;
        GRANT SELECT,INSERT ON formal_schedule_occurrence_sources TO gridcrew;
    END IF;
END $$;
"""

ORIGINAL_TASK_GRAPH = r"""
CREATE OR REPLACE FUNCTION gridcrew_formal_task_graph() RETURNS trigger LANGUAGE plpgsql AS $$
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
"""


ORIGINAL_SCHEDULE_GRAPH = r"""
CREATE OR REPLACE FUNCTION gridcrew_formal_schedule_revision_graph()
RETURNS trigger LANGUAGE plpgsql AS $$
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
"""


def _receipt_schedule_graph() -> str:
    old = "OR d->>'owner_principal_id' IS DISTINCT FROM e.owner_principal_id::text"
    assert ORIGINAL_SCHEDULE_GRAPH.count(old) == 1
    # The immutable pin was checked against the actual owner at creation. A later
    # native acknowledgement confirms that historical choice, even after transfer.
    # Release-time ownership may differ from ownership at Schedule creation too.
    graph = ORIGINAL_SCHEDULE_GRAPH.replace(old, "")
    return graph.replace(
        "e.status<>'active' OR r.status<>'executable'",
        "e.status<>'active' OR r.status<>'executable'\n"
        "        OR d->>'owner_principal_id' IS DISTINCT FROM e.owner_principal_id::text",
    )


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def _scheduled_task_graph() -> str:
    declared = "    o outbox_events%ROWTYPE; d jsonb; q jsonb; ref jsonb; expected_role text;"
    selected = """       OR a.employee_id IS NULL OR NOT a.enabled OR a.release_id<>r.id
       OR a.revision<>b.activation_revision OR a.organization_id<>t.organization_id"""
    assert ORIGINAL_TASK_GRAPH.count(declared) == 1
    graph = ORIGINAL_TASK_GRAPH.replace(
        declared, declared + "\n    src formal_schedule_occurrence_sources%ROWTYPE;"
    )
    graph = graph.replace(
        "    IF d->>'schema_version'",
        """    SELECT * INTO src FROM formal_schedule_occurrence_sources
        WHERE tenant_id=tenant AND task_id=identity;
    IF d->>'schema_version'""",
        1,
    )
    assert graph.count(selected) == 1
    graph = graph.replace(
        selected,
        """       OR a.employee_id IS NULL OR NOT a.enabled
       OR a.organization_id<>t.organization_id
       OR (src.task_id IS NULL AND (a.release_id<>r.id OR a.revision<>b.activation_revision))
       OR (src.task_id IS NOT NULL AND a.revision<b.activation_revision)""",
    )
    return graph.replace(
        "    RETURN NEW;",
        """    IF src.task_id IS NOT NULL OR
       o.payload#>>'{result,formal_schedule_origin_checksum}' IS NOT NULL THEN
        PERFORM gridcrew_check_formal_schedule_occurrence(tenant,identity);
    END IF;
    RETURN NEW;""",
    )


def upgrade() -> None:
    _execute(SOURCE_DDL + _scheduled_task_graph() + _receipt_schedule_graph())


def downgrade() -> None:
    _execute(
        """
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM formal_schedule_occurrence_sources) OR EXISTS
            (SELECT 1 FROM outbox_events
             WHERE payload#>>'{result,formal_schedule_origin_checksum}' IS NOT NULL) THEN
            RAISE EXCEPTION 'formal Schedule occurrence history prevents destructive downgrade';
        END IF;
    END $$;
    """
    )
    _execute(ORIGINAL_TASK_GRAPH)
    _execute(ORIGINAL_SCHEDULE_GRAPH)
    _execute("""
    DROP TABLE formal_schedule_occurrence_sources;
    DROP FUNCTION gridcrew_formal_schedule_occurrence_graph();
    DROP FUNCTION gridcrew_check_formal_schedule_occurrence(uuid,uuid);
    """)
