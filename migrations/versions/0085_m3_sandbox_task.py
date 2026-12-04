"""One immutable sandbox Task source; existing Temporal and budget kernels remain authoritative."""

from importlib import import_module
from typing import Any

from alembic import context, op

revision = "0085_m3_sandbox_task"
down_revision = "0084_m3_compact_prompt_suite"
branch_labels = None
depends_on = None

FUNCTION = "gridcrew_suite_version_guard"
PREVIOUS = import_module("migrations.versions.0084_m3_compact_prompt_suite")
OLD_CODE = PREVIOUS.NEW_CODE
NEW_CODE = "3b0520791305b67a57f3506876b93743070750797ea85d464ae8761ff4042860"
OLD_CHECK = PREVIOUS.NEW_CHECK
NEW_CHECK = OLD_CHECK[:-1] + ",\n                    '" + NEW_CODE + "')"
SUITE_DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'='__NEW_CODE__') THEN
        RAISE EXCEPTION 'sandbox source suite history prevents destructive downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__NEW_CODE__", NEW_CODE)


def original_body() -> str:
    body: str = PREVIOUS.updated_body()
    if body.count(OLD_CHECK) != 1 or PREVIOUS.NEW_CODE != OLD_CODE:
        raise ValueError("Unexpected original sandbox-source scoring guard")
    return body


def updated_body() -> str:
    return original_body().replace(OLD_CHECK, NEW_CHECK, 1)


LEGACY_GUARD: str = import_module(
    "migrations.versions.0057_m3_qualified_task_purpose"
).UPGRADE.split("CREATE FUNCTION gridcrew_evaluation_task_requires_source()", 1)[0]
OLD_PURPOSES = "NOT IN ('evaluation','formal')"
NEW_PURPOSES = "NOT IN ('evaluation','formal','sandbox')"


def sandbox_guard() -> str:
    if LEGACY_GUARD.count(OLD_PURPOSES) != 1:
        raise ValueError("Unexpected original qualified Task purpose guard")
    return LEGACY_GUARD.replace(OLD_PURPOSES, NEW_PURPOSES, 1)


DDL = r"""
CREATE TABLE sandbox_task_bindings (
    tenant_id UUID NOT NULL, task_id UUID NOT NULL, employee_id UUID NOT NULL,
    release_id UUID NOT NULL, context_id UUID NOT NULL, dataset_id UUID NOT NULL,
    dataset_version INTEGER NOT NULL, round_account_id UUID NOT NULL,
    request_checksum VARCHAR(64) NOT NULL, document JSONB NOT NULL,
    checksum VARCHAR(64) NOT NULL, created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id,task_id),
    CONSTRAINT fk_sandbox_task FOREIGN KEY (tenant_id,task_id) REFERENCES tasks(tenant_id,id),
    CONSTRAINT fk_sandbox_candidate FOREIGN KEY (tenant_id,employee_id,release_id)
        REFERENCES employee_releases(tenant_id,digital_employee_id,id),
    CONSTRAINT fk_sandbox_context FOREIGN KEY (tenant_id,employee_id,context_id)
        REFERENCES employee_evaluation_contexts(tenant_id,employee_id,id),
    CONSTRAINT fk_sandbox_dataset FOREIGN KEY (tenant_id,dataset_id,dataset_version)
        REFERENCES dataset_versions(tenant_id,dataset_id,version),
    CONSTRAINT fk_sandbox_round FOREIGN KEY (tenant_id,round_account_id)
        REFERENCES model_budget_accounts(tenant_id,id),
    CONSTRAINT ck_sandbox_hashes CHECK (checksum ~ '^[0-9a-f]{64}$'
        AND request_checksum ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_sandbox_document CHECK (jsonb_typeof(document)='object'
        AND octet_length(document::text)<=65536)
);
CREATE TRIGGER sandbox_task_binding_immutable BEFORE UPDATE OR DELETE ON sandbox_task_bindings
    FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();
CREATE FUNCTION gridcrew_sandbox_task_graph() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE b sandbox_task_bindings%ROWTYPE; t tasks%ROWTYPE; r employee_releases%ROWTYPE;
    c employee_evaluation_contexts%ROWTYPE; ds dataset_versions%ROWTYPE;
    d jsonb; m jsonb; q jsonb; cp jsonb; ref jsonb; source_ref jsonb;
    tenant uuid; identity uuid; ordinal bigint; input_count integer:=0;
BEGIN
    tenant:=NEW.tenant_id;
    IF TG_TABLE_NAME='tasks' THEN identity:=NEW.id; ELSE identity:=NEW.task_id; END IF;
    SELECT * INTO b FROM sandbox_task_bindings WHERE tenant_id=tenant AND task_id=identity;
    SELECT * INTO t FROM tasks WHERE tenant_id=tenant AND id=identity;
    IF b.task_id IS NULL OR t.id IS NULL THEN
        RAISE EXCEPTION 'sandbox Task requires its original immutable binding';
    END IF;
    d:=b.document; m:=d->'input_manifest'; q:=d->'request';
    SELECT * INTO r FROM employee_releases WHERE tenant_id=tenant AND id=b.release_id;
    SELECT * INTO c FROM employee_evaluation_contexts WHERE tenant_id=tenant AND id=b.context_id;
    SELECT * INTO ds FROM dataset_versions WHERE tenant_id=tenant
        AND dataset_id=b.dataset_id AND version=b.dataset_version;
    IF d->>'schema_version' IS DISTINCT FROM '1'
       OR m IS DISTINCT FROM t.input_manifest OR m->>'purpose' IS DISTINCT FROM 'sandbox'
       OR m->>'schema_version' IS DISTINCT FROM '2'
       OR d->>'task_id' IS DISTINCT FROM identity::text
       OR d#>>'{scope,tenant_id}' IS DISTINCT FROM tenant::text
       OR d#>>'{scope,organization_id}' IS DISTINCT FROM t.organization_id::text
       OR d#>>'{scope,workspace_id}' IS DISTINCT FROM t.workspace_id::text
       OR d->>'release_id' IS DISTINCT FROM b.release_id::text
       OR d->>'employee_id' IS DISTINCT FROM b.employee_id::text
       OR d->>'evaluation_context_id' IS DISTINCT FROM b.context_id::text
       OR d->>'requested_by' IS DISTINCT FROM t.requester_principal_id::text
       OR d->>'owner_principal_id' IS DISTINCT FROM t.owner_principal_id::text
       OR d->>'goal' IS DISTINCT FROM t.goal OR d->>'risk_level' IS DISTINCT FROM t.risk_level
       OR d->>'input_digest' IS DISTINCT FROM t.input_digest
       OR d->>'request_checksum' IS DISTINCT FROM b.request_checksum
       OR d->>'round_account_id' IS DISTINCT FROM b.round_account_id::text
       OR (d->>'created_at')::timestamptz IS DISTINCT FROM b.created_at
       OR t.created_at IS DISTINCT FROM b.created_at OR t.employee_release_id<>b.release_id
       OR r.id IS NULL OR r.source_kind<>'assembly' OR r.status<>'executable'
       OR r.digital_employee_id<>b.employee_id OR q->>'candidate_checksum' IS DISTINCT
            FROM r.checksum
       OR (d->>'release_version')::integer IS DISTINCT FROM r.release_version
       OR d->>'dependency_checksum' IS DISTINCT FROM r.dependency_checksum
       OR c.id IS NULL OR c.employee_id<>b.employee_id OR c.organization_id<>t.organization_id
       OR c.workspace_id<>t.workspace_id OR d->>'execution_principal_id' IS DISTINCT
            FROM c.principal_id::text
       OR m->>'execution_principal_id' IS DISTINCT FROM c.principal_id::text
       OR m->>'evaluation_context_id' IS DISTINCT FROM c.id::text
       OR m->>'employee_id' IS DISTINCT FROM b.employee_id::text
       OR NOT EXISTS (SELECT 1 FROM employee_release_evaluation_bindings rb
            WHERE rb.tenant_id=tenant AND rb.release_id=r.id AND rb.context_id=c.id
            AND rb.employee_id=b.employee_id)
       OR ds.dataset_id IS NULL OR ds.checksum IS DISTINCT FROM q#>>'{dataset,checksum}'
       OR q#>>'{dataset,dataset_id}' IS DISTINCT FROM b.dataset_id::text
       OR (q#>>'{dataset,version}')::integer IS DISTINCT FROM b.dataset_version
       OR EXISTS (SELECT 1 FROM evaluation_case_tasks ect WHERE ect.tenant_id=tenant
            AND ect.task_id=identity)
       OR jsonb_typeof(d->'copies') IS DISTINCT FROM 'array'
       OR jsonb_array_length(d->'copies') NOT BETWEEN 1 AND 32
       OR (t.risk_level='high' AND (m->>'require_approval' IS DISTINCT FROM 'true'
            OR m->>'approver_principal_id' IS NULL))
       OR m->>'approver_principal_id' IS DISTINCT FROM q#>>'{human_approval,approver_principal_id}'
       OR m->>'escalation_principal_id' IS DISTINCT
            FROM q#>>'{human_approval,escalation_principal_id}'
       OR NOT EXISTS (SELECT 1 FROM model_budget_task_bindings mb
            JOIN model_budget_accounts ba ON (ba.tenant_id,ba.id)=(mb.tenant_id,mb.round_account_id)
            WHERE mb.tenant_id=tenant AND mb.task_id=identity
            AND mb.round_account_id=b.round_account_id
            AND mb.created_by=t.requester_principal_id AND mb.created_at=b.created_at
            AND mb.profile_key='m3-acceptance-v1' AND ba.profile_key=mb.profile_key
            AND ba.kind='round' AND ba.bucket_key='sandbox:'||b.round_account_id::text
            AND ba.limit_amount>0 AND ba.limit_amount<=30) THEN
        RAISE EXCEPTION 'sandbox original Task, candidate, Dataset or budget facts differ';
    END IF;
    FOR cp,ordinal IN SELECT value,ordinality FROM jsonb_array_elements(d->'copies')
            WITH ORDINALITY LOOP
        ref:=cp->'isolated'; source_ref:=cp->'original'; input_count:=input_count+1;
        IF ref->>'checksum' IS DISTINCT FROM source_ref->>'checksum'
           OR ref->>'artifact_id'=source_ref->>'artifact_id'
           OR ref IS DISTINCT FROM (CASE WHEN ordinal=1 THEN m->'goal_input'
            ELSE m->'sources'->(ordinal::int-2) END)
           OR NOT EXISTS (SELECT 1 FROM task_input_artifacts ti
                JOIN artifact_versions av ON (av.tenant_id,av.artifact_id,av.version)
                    =(ti.tenant_id,ti.artifact_id,ti.artifact_version)
                JOIN artifacts ar ON (ar.tenant_id,ar.id)=(av.tenant_id,av.artifact_id)
                JOIN artifact_versions ov ON ov.tenant_id=tenant
            AND ov.artifact_id=(source_ref->>'artifact_id')::uuid
                    AND ov.version=(source_ref->>'artifact_version')::integer
                JOIN artifacts oa ON (oa.tenant_id,oa.id)=(ov.tenant_id,ov.artifact_id)
                WHERE ti.tenant_id=tenant AND ti.task_id=identity
                AND ti.artifact_id=(ref->>'artifact_id')::uuid
                AND ti.artifact_version=(ref->>'artifact_version')::integer
                AND ti.input_role=CASE WHEN ordinal=1 THEN 'primary' ELSE 'source' END
                AND ar.workspace_id=t.workspace_id AND ar.status='active'
                AND oa.workspace_id=(ds.snapshot->>'workspace_id')::uuid AND oa.status='active'
                AND av.checksum=ref->>'checksum' AND ov.checksum=av.checksum
                AND av.size_bytes=ov.size_bytes AND av.media_type=ov.media_type
                AND av.storage_status='available' AND ov.storage_status='available'
                AND av.scan_status IN ('not_scanned','clean')
            AND ov.scan_status IN ('not_scanned','clean')) THEN
            RAISE EXCEPTION 'sandbox input requires its original bytes and distinct isolated copy';
        END IF;
        IF ordinal=1 AND NOT EXISTS (SELECT 1 FROM evaluation_case_inputs ci
            WHERE ci.tenant_id=tenant AND ci.dataset_id=b.dataset_id
            AND ci.dataset_version=b.dataset_version
            AND ci.case_id=q->>'case_id' AND ci.artifact_id=(source_ref->>'artifact_id')::uuid
            AND ci.artifact_version=(source_ref->>'artifact_version')::integer
            AND ci.checksum=source_ref->>'checksum') THEN
            RAISE EXCEPTION 'sandbox goal requires its one original registered Dataset input';
        END IF;
        IF ordinal>1 AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(ds.snapshot->'fixtures') f
            WHERE f->'artifact'=source_ref) THEN
            RAISE EXCEPTION 'sandbox source copy is outside the original Dataset';
        END IF;
    END LOOP;
    IF input_count<>(SELECT count(*) FROM task_input_artifacts WHERE tenant_id=tenant
            AND task_id=identity)
       OR input_count<>1+jsonb_array_length(m->'sources')
       OR NOT EXISTS (SELECT 1 FROM temporal_dispatch_records td WHERE td.tenant_id=tenant
            AND td.kind='start' AND td.target_id=identity AND td.status='pending'
            AND td.actor_id=t.requester_principal_id AND td.payload->>'release_id'=r.id::text
            AND td.payload->>'release_checksum'=r.checksum
            AND td.payload->>'input_digest'=t.input_digest)
       OR NOT EXISTS (SELECT 1 FROM outbox_events o JOIN audit_events au
            ON au.tenant_id=o.tenant_id AND au.object_id=o.aggregate_id
            WHERE o.tenant_id=tenant AND o.aggregate_type='task' AND o.aggregate_id=identity
            AND o.event_type='gridcrew.task.create.v1' AND o.actor_id=t.requester_principal_id
            AND o.payload#>>'{result,sandbox_binding_checksum}'=b.checksum
            AND o.payload#>>'{result,counts_toward_evaluation}'='false'
            AND au.object_type='task' AND au.action='task:create'
            AND au.actor_id=t.requester_principal_id AND au.reason=q->>'reason'
            AND au.after_summary=o.payload->'result') THEN
        RAISE EXCEPTION 'sandbox Task requires original inputs, Temporal intent and atomic audit';
    END IF;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER sandbox_task_source AFTER INSERT ON sandbox_task_bindings
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION gridcrew_sandbox_task_graph();
CREATE CONSTRAINT TRIGGER sandbox_task_requires_source AFTER INSERT ON tasks
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (NEW.input_manifest->>'schema_version'='2' AND NEW.input_manifest->>'purpose'='sandbox')
    EXECUTE FUNCTION gridcrew_sandbox_task_graph();
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gridcrew') THEN
        REVOKE UPDATE,DELETE ON sandbox_task_bindings FROM gridcrew;
        GRANT SELECT,INSERT ON sandbox_task_bindings TO gridcrew;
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
    if NEW_CODE == "0" * 64:
        raise ValueError("The sandbox scoring source has not been frozen")
    _execute(sandbox_guard())
    _execute(DDL)
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    _execute(helper.replacement_sql(FUNCTION, original_body(), updated_body()))


def downgrade() -> None:
    if NEW_CODE == "0" * 64:
        raise ValueError("The sandbox scoring source has not been frozen")
    _execute(SUITE_DOWNGRADE_GUARD)
    _execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM sandbox_task_bindings) OR EXISTS
            (SELECT 1 FROM tasks WHERE input_manifest->>'purpose'='sandbox') THEN
            RAISE EXCEPTION 'sandbox Task history prevents destructive downgrade';
        END IF;
    END $$;
    DROP TRIGGER sandbox_task_requires_source ON tasks;
    DROP TABLE sandbox_task_bindings;
    DROP FUNCTION gridcrew_sandbox_task_graph();
    """)
    _execute(LEGACY_GUARD)
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    _execute(helper.replacement_sql(FUNCTION, updated_body(), original_body()))
