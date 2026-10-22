"""Append-only bounded calibration facts over the existing Tasks and funding ledger."""

from typing import Any

from alembic import context, op

revision = "0052_m3_model_calibration"
down_revision = "0051_m3_schedule_occurrence"
branch_labels = None
depends_on = None

DDL = r"""
CREATE TABLE model_calibration_runs (
	tenant_id UUID NOT NULL,
	run_id UUID NOT NULL,
	checksum VARCHAR(64) NOT NULL,
	document JSONB NOT NULL,
	PRIMARY KEY (tenant_id, run_id),
	FOREIGN KEY(tenant_id) REFERENCES tenants (id),
	CONSTRAINT ck_calibration_plan_hash CHECK (checksum ~ '^[0-9a-f]{64}$'),
	CONSTRAINT ck_calibration_plan_size CHECK (jsonb_typeof(document)='object' AND
    octet_length(document::text)<=16384)
);
CREATE TABLE model_calibration_tasks (
	tenant_id UUID NOT NULL,
	task_id UUID NOT NULL,
	run_id UUID NOT NULL,
	target_key VARCHAR(64) NOT NULL,
	PRIMARY KEY (tenant_id, task_id),
	FOREIGN KEY(tenant_id, run_id) REFERENCES model_calibration_runs (tenant_id, run_id),
	FOREIGN KEY(tenant_id, task_id) REFERENCES tasks (tenant_id, id),
	CONSTRAINT uq_calibration_target UNIQUE (tenant_id, run_id, target_key),
	CONSTRAINT uq_calibration_run_task UNIQUE (tenant_id, run_id, task_id),
	CONSTRAINT ck_calibration_target CHECK (target_key IN
    ('bailian.cn.flash.20260715','ark.cn.lite.260915'))
);
CREATE TABLE model_calibration_sends (
	tenant_id UUID NOT NULL,
	call_id UUID NOT NULL,
	run_id UUID NOT NULL,
	task_id UUID NOT NULL,
	number INTEGER NOT NULL,
	input_evidence_id UUID NOT NULL,
	payload_checksum VARCHAR(64) NOT NULL,
	namespace VARCHAR(128) NOT NULL,
	workflow_id VARCHAR(256) NOT NULL,
	workflow_run_id VARCHAR(64) NOT NULL,
	sent_at TIMESTAMP WITH TIME ZONE NOT NULL,
	probe JSONB NOT NULL,
	PRIMARY KEY (tenant_id, call_id),
	FOREIGN KEY(tenant_id, run_id, task_id) REFERENCES model_calibration_tasks (tenant_id, run_id,
    task_id),
	FOREIGN KEY(tenant_id, input_evidence_id) REFERENCES evidence (tenant_id, id),
	CONSTRAINT uq_calibration_probe_send UNIQUE (tenant_id, task_id, number),
	CONSTRAINT ck_calibration_probe_number CHECK (number BETWEEN 1 AND 4),
	CONSTRAINT ck_calibration_payload_hash CHECK (payload_checksum ~ '^[0-9a-f]{64}$')
);
CREATE TABLE model_calibration_receipts (
	tenant_id UUID NOT NULL,
	call_id UUID NOT NULL,
	output_evidence_id UUID NOT NULL,
	checksum VARCHAR(64) NOT NULL,
	document JSONB NOT NULL,
	PRIMARY KEY (tenant_id, call_id),
	FOREIGN KEY(tenant_id, call_id) REFERENCES model_calibration_sends (tenant_id, call_id),
	FOREIGN KEY(tenant_id, output_evidence_id) REFERENCES evidence (tenant_id, id),
	CONSTRAINT ck_calibration_receipt_hash CHECK (checksum ~ '^[0-9a-f]{64}$'),
	CONSTRAINT ck_calibration_receipt_size CHECK (jsonb_typeof(document)='object' AND
    octet_length(document::text)<=16384)
);
CREATE TABLE model_calibration_stops (
	tenant_id UUID NOT NULL,
	run_id UUID NOT NULL,
	reason VARCHAR(64) NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (tenant_id, run_id),
	FOREIGN KEY(tenant_id, run_id) REFERENCES model_calibration_runs (tenant_id, run_id)
);
CREATE TRIGGER model_calibration_runs_immutable BEFORE UPDATE OR DELETE ON
    model_calibration_runs FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

CREATE TRIGGER model_calibration_tasks_immutable BEFORE UPDATE OR DELETE ON
    model_calibration_tasks FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

CREATE TRIGGER model_calibration_sends_immutable BEFORE UPDATE OR DELETE ON
    model_calibration_sends FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

CREATE TRIGGER model_calibration_receipts_immutable BEFORE UPDATE OR DELETE ON
    model_calibration_receipts FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

CREATE TRIGGER model_calibration_stops_immutable BEFORE UPDATE OR DELETE ON
    model_calibration_stops FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

CREATE FUNCTION gridcrew_calibration_graph() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE p model_calibration_runs%ROWTYPE; d jsonb; x jsonb; t tasks%ROWTYPE;
    b model_calibration_tasks%ROWTYPE; a model_budget_accounts%ROWTYPE;
    r model_budget_reservations%ROWTYPE; op activity_operations%ROWTYPE;
    n integer; identity uuid; tenant uuid;
BEGIN
    tenant:=NEW.tenant_id;
    IF TG_TABLE_NAME='model_calibration_receipts' THEN
        SELECT run_id INTO identity FROM model_calibration_sends
            WHERE tenant_id=tenant AND call_id=NEW.call_id;
    ELSE identity:=NEW.run_id; END IF;
    SELECT * INTO p FROM model_calibration_runs WHERE tenant_id=tenant AND run_id=identity;
    d:=p.document;
    IF p.run_id IS NULL OR d->>'profile' IS DISTINCT FROM 'gridcrew.model.calibration.plan.v1'
       OR d->>'tenant_id' IS DISTINCT FROM tenant::text
       OR d->>'run_id' IS DISTINCT FROM identity::text
       OR d->>'metering_status' IS DISTINCT FROM 'unverified'
       OR d->>'price_status' IS DISTINCT FROM 'public_reference_only'
       OR d->>'input_stop_threshold' IS DISTINCT FROM '8000'
       OR d->>'output_token_budget' IS DISTINCT FROM '64'
       OR d->>'request_limit' IS DISTINCT FROM '8'
       OR d->>'task_request_limit' IS DISTINCT FROM '4'
       OR d->>'task_hold_cny' IS DISTINCT FROM '1.00000000'
       OR d->>'run_hold_limit_cny' IS DISTINCT FROM '2.00000000'
       OR d->>'reference_price_checksum' IS DISTINCT FROM
          '6e75d7741c13bd26ad90ebc31f47eba79c109289bcf31ec0543a331c6fdd3c2d'
       OR encode(sha256(convert_to(gridcrew_m3_canonical_json(d),'UTF8')),'hex')<>p.checksum
       OR jsonb_typeof(d->'tasks') IS DISTINCT FROM 'array'
       OR jsonb_array_length(d->'tasks') NOT BETWEEN 1 AND 2 THEN
        RAISE EXCEPTION 'calibration requires its bounded original plan';
    END IF;
    SELECT count(*) INTO n FROM model_calibration_tasks WHERE tenant_id=tenant AND run_id=identity;
    IF n<>jsonb_array_length(d->'tasks') THEN
        RAISE EXCEPTION 'calibration Task graph differs from original plan';
    END IF;
    FOR x IN SELECT value FROM jsonb_array_elements(d->'tasks') LOOP
        SELECT * INTO b FROM model_calibration_tasks WHERE tenant_id=tenant AND run_id=identity
            AND task_id=(x->>'task_id')::uuid;
        SELECT * INTO t FROM tasks WHERE tenant_id=tenant AND id=b.task_id;
        SELECT * INTO a FROM model_budget_accounts WHERE tenant_id=tenant AND id=(
            SELECT round_account_id FROM model_budget_task_bindings
            WHERE tenant_id=tenant AND task_id=b.task_id);
        SELECT * INTO op FROM activity_operations WHERE tenant_id=tenant AND task_id=b.task_id
            AND operation_type='model_calibration' AND target_type='task' AND target_id=b.task_id;
        SELECT * INTO r FROM model_budget_reservations WHERE tenant_id=tenant
            AND operation_id=op.operation_id;
        IF b.task_id IS NULL OR t.id IS NULL OR a.id IS NULL OR r.id IS NULL
           OR b.target_key IS DISTINCT FROM x#>>'{target,target_key}'
           OR t.employee_release_id IS DISTINCT FROM (x->>'employee_release_id')::uuid
           OR t.organization_id IS DISTINCT FROM (d->>'organization_id')::uuid
           OR t.workspace_id IS DISTINCT FROM (d->>'workspace_id')::uuid
           OR t.requester_principal_id IS DISTINCT FROM (d->>'requester_principal_id')::uuid
           OR t.owner_principal_id<>t.requester_principal_id
           OR t.input_digest<>p.checksum OR t.input_manifest IS DISTINCT FROM jsonb_build_object(
                'profile',d->>'profile','plan_checksum',p.checksum,
                'run_id',identity::text,'target_key',b.target_key)
           OR a.profile_key<>'m3-acceptance-v1' OR a.kind<>'round' OR a.limit_amount>2
           OR a.bucket_key<>'calibration:'||identity::text
           OR r.amount<>1 OR r.request_hash<>p.checksum OR op.request_hash<>p.checksum THEN
            RAISE EXCEPTION 'calibration requires original Task and shared one-yuan hold';
        END IF;
    END LOOP;
    IF (SELECT count(*) FROM model_calibration_sends WHERE tenant_id=tenant AND
    run_id=identity)>8 THEN
        RAISE EXCEPTION 'calibration request limit exceeded';
    END IF;
    IF EXISTS (SELECT 1 FROM model_calibration_receipts q
        JOIN model_calibration_sends s USING(tenant_id,call_id)
        WHERE s.tenant_id=tenant AND s.run_id=identity AND (
            q.document->>'metering_status' IS DISTINCT FROM 'unverified'
            OR q.document->>'actual_cost_status' IS DISTINCT FROM 'unknown'
            OR
    q.checksum<>encode(sha256(convert_to(gridcrew_m3_canonical_json(q.document),'UTF8')),'hex')
        )) THEN RAISE EXCEPTION 'calibration cannot certify normal metering or billing'; END IF;
    RETURN NEW;
END $$;

CREATE CONSTRAINT TRIGGER model_calibration_runs_graph AFTER INSERT ON model_calibration_runs
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION gridcrew_calibration_graph();

CREATE CONSTRAINT TRIGGER model_calibration_tasks_graph AFTER INSERT ON model_calibration_tasks
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION gridcrew_calibration_graph();

CREATE CONSTRAINT TRIGGER model_calibration_sends_graph AFTER INSERT ON model_calibration_sends
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION gridcrew_calibration_graph();

CREATE CONSTRAINT TRIGGER model_calibration_receipts_graph AFTER INSERT ON
    model_calibration_receipts DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
    gridcrew_calibration_graph();

CREATE CONSTRAINT TRIGGER model_calibration_stops_graph AFTER INSERT ON model_calibration_stops
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION gridcrew_calibration_graph();

ALTER TABLE temporal_dispatch_records DROP CONSTRAINT ck_temporal_dispatch_kind;
ALTER TABLE temporal_dispatch_records ADD CONSTRAINT ck_temporal_dispatch_kind CHECK (
    kind IN
    ('start','update','signal','schedule_control','evaluation','publication','calibration'));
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
        IF EXISTS (SELECT 1 FROM model_calibration_runs) OR EXISTS
            (SELECT 1 FROM temporal_dispatch_records WHERE kind='calibration') THEN
            RAISE EXCEPTION 'calibration history prevents destructive downgrade';
        END IF;
    END $$;
    DROP TABLE model_calibration_receipts, model_calibration_sends,
        model_calibration_stops, model_calibration_tasks, model_calibration_runs;
    DROP FUNCTION gridcrew_calibration_graph();
    ALTER TABLE temporal_dispatch_records DROP CONSTRAINT ck_temporal_dispatch_kind;
    ALTER TABLE temporal_dispatch_records ADD CONSTRAINT ck_temporal_dispatch_kind CHECK (
        kind IN ('start','update','signal','schedule_control','evaluation','publication'));
    """)
