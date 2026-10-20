"""Original publication owner and source-bound qualification on the existing Release."""

from typing import Any

from alembic import context, op

revision = "0047_m3_employee_publication"
down_revision = "0046_m3_evaluation_workflow"
branch_labels = None
depends_on = None

DDL = r"""
CREATE TABLE employee_publication_operations (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    employee_id uuid NOT NULL,
    organization_id uuid NOT NULL,
    release_id uuid NOT NULL,
    request_checksum varchar(64) NOT NULL,
    snapshot_checksum varchar(64) NOT NULL,
    snapshot jsonb NOT NULL,
    requested_by uuid NOT NULL,
    requested_at timestamptz NOT NULL,
    actor_type varchar(32) NOT NULL,
    correlation_id varchar(256) NOT NULL,
    trace_id varchar(256) NOT NULL,
    CONSTRAINT uq_employee_publication_operation_tenant UNIQUE (tenant_id,id),
    CONSTRAINT uq_employee_publication_operation_release UNIQUE
    (tenant_id,employee_id,release_id,id),
    CONSTRAINT fk_employee_publication_operation_release FOREIGN KEY
    (tenant_id,employee_id,release_id)
        REFERENCES employee_releases(tenant_id,digital_employee_id,id),
    CONSTRAINT fk_employee_publication_operation_organization FOREIGN KEY
    (tenant_id,organization_id)
        REFERENCES organizations(tenant_id,id),
    CONSTRAINT fk_employee_publication_operation_requester FOREIGN KEY (tenant_id,requested_by)
        REFERENCES tenant_memberships(tenant_id,principal_id),
    CONSTRAINT ck_employee_publication_operation_checksums CHECK
        (request_checksum ~ '^[0-9a-f]{64}$' AND snapshot_checksum ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_employee_publication_operation_snapshot CHECK
        (jsonb_typeof(snapshot)='object' AND octet_length(snapshot::text)<=8192),
    CONSTRAINT ck_employee_publication_operation_actor CHECK
        (actor_type IN ('human','digital_employee','service') AND
        length(correlation_id) BETWEEN 1 AND 256 AND length(trace_id) BETWEEN 1 AND 256)
);
CREATE TRIGGER employee_publication_operation_immutable
    BEFORE UPDATE OR DELETE ON employee_publication_operations
    FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

ALTER TABLE evaluation_gate_decisions DROP CONSTRAINT ck_evaluation_gate_closed_s1;
ALTER TABLE evaluation_gate_decisions ADD COLUMN publication_operation_id uuid;
ALTER TABLE evaluation_gate_decisions ADD COLUMN source jsonb;
ALTER TABLE evaluation_gate_decisions ADD COLUMN source_checksum varchar(64);
ALTER TABLE evaluation_gate_decisions ADD CONSTRAINT fk_evaluation_gate_publication_operation
    FOREIGN KEY (tenant_id,employee_id,release_id,publication_operation_id)
    REFERENCES employee_publication_operations(tenant_id,employee_id,release_id,id);
ALTER TABLE evaluation_gate_decisions ADD CONSTRAINT uq_evaluation_gate_publication_operation
    UNIQUE (tenant_id,publication_operation_id);
ALTER TABLE evaluation_gate_decisions ADD CONSTRAINT ck_evaluation_gate_publication_source CHECK (
    (decision='pending' AND publication_operation_id IS NULL AND source IS NULL AND
    source_checksum IS NULL)
    OR (decision IN ('passed','failed','unknown') AND publication_operation_id IS NOT NULL
    AND source IS NOT NULL AND source_checksum IS NOT NULL AND jsonb_typeof(source)='object'
    AND octet_length(source::text)<=32768 AND source_checksum ~ '^[0-9a-f]{64}$'));

ALTER TABLE temporal_dispatch_records DROP CONSTRAINT ck_temporal_dispatch_kind;
ALTER TABLE temporal_dispatch_records ADD CONSTRAINT ck_temporal_dispatch_kind
    CHECK (kind IN ('start','update','signal','schedule_control','evaluation','publication'));
CREATE UNIQUE INDEX uq_temporal_publication_operation ON
    temporal_dispatch_records(tenant_id,target_id)
    WHERE kind='publication';

CREATE FUNCTION gridcrew_publication_operation_source() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE r employee_releases%ROWTYPE; org uuid; owner_kind text;
BEGIN
    SELECT * INTO r FROM employee_releases WHERE tenant_id=NEW.tenant_id AND id=NEW.release_id;
    SELECT p.organization_id INTO org FROM digital_employees e JOIN positions p
        ON p.tenant_id=e.tenant_id AND p.id=e.position_id
        JOIN organizations g ON g.tenant_id=p.tenant_id AND g.id=p.organization_id
        WHERE e.tenant_id=NEW.tenant_id AND e.id=NEW.employee_id AND e.status='active'
        AND p.status='active' AND g.status='active';
    SELECT actor_type INTO owner_kind FROM principals WHERE id=NEW.requested_by AND status='active';
    IF r.id IS NULL OR r.source_kind<>'assembly' OR r.status<>'executable'
       OR org IS DISTINCT FROM NEW.organization_id OR owner_kind IS DISTINCT FROM NEW.actor_type
       OR NEW.snapshot#>>'{reference,operation_id}' IS DISTINCT FROM NEW.id::text
       OR NEW.snapshot#>>'{reference,tenant_id}' IS DISTINCT FROM NEW.tenant_id::text
       OR NEW.snapshot#>>'{reference,release_id}' IS DISTINCT FROM NEW.release_id::text
       OR NEW.snapshot#>>'{reference,request_checksum}' IS DISTINCT FROM NEW.request_checksum
       OR NEW.snapshot->>'employee_id' IS DISTINCT FROM NEW.employee_id::text
       OR NEW.snapshot->>'organization_id' IS DISTINCT FROM NEW.organization_id::text
       OR NEW.snapshot->>'requested_by' IS DISTINCT FROM NEW.requested_by::text
       OR NEW.snapshot#>>'{request,candidate_checksum}' IS DISTINCT FROM r.checksum
       OR NEW.snapshot#>>'{request,dependency_checksum}' IS DISTINCT FROM r.dependency_checksum THEN
        RAISE EXCEPTION 'publication operation requires its original scoped assembly';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER employee_publication_operation_source BEFORE INSERT ON
    employee_publication_operations
    FOR EACH ROW EXECUTE FUNCTION gridcrew_publication_operation_source();

CREATE FUNCTION gridcrew_publication_intent_source() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE o employee_publication_operations%ROWTYPE;
BEGIN
    IF NEW.kind<>'publication' THEN RETURN NEW; END IF;
    SELECT * INTO o FROM employee_publication_operations WHERE tenant_id=NEW.tenant_id AND
    id=NEW.target_id;
    IF o.id IS NULL OR NEW.actor_id<>o.requested_by
       OR NEW.command_id::text IS DISTINCT FROM o.snapshot#>>'{reference,command_id}'
       OR NEW.payload->'reference' IS DISTINCT FROM o.snapshot->'reference'
       OR NEW.payload->>'actor_type' IS DISTINCT FROM o.actor_type
       OR NEW.payload->>'correlation_id' IS DISTINCT FROM o.correlation_id
       OR NEW.payload->>'trace_id' IS DISTINCT FROM o.trace_id
       OR NEW.payload-ARRAY['reference','actor_type','correlation_id','trace_id']<>'{}'::jsonb
       OR NEW.expires_at<>o.requested_at+INTERVAL '24 hours' THEN
        RAISE EXCEPTION 'publication intent differs from its original operation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER publication_intent_source BEFORE INSERT ON temporal_dispatch_records
    FOR EACH ROW EXECUTE FUNCTION gridcrew_publication_intent_source();

CREATE FUNCTION gridcrew_publication_intent_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.kind='publication' THEN
        IF TG_OP='DELETE' THEN RAISE EXCEPTION 'publication command history is append-only'; END IF;
        IF ROW(NEW.id,NEW.tenant_id,NEW.kind,NEW.target_id,NEW.command_id,NEW.payload,
            NEW.payload_hash,NEW.actor_id,NEW.expires_at,NEW.created_at) IS DISTINCT FROM
           ROW(OLD.id,OLD.tenant_id,OLD.kind,OLD.target_id,OLD.command_id,OLD.payload,
            OLD.payload_hash,OLD.actor_id,OLD.expires_at,OLD.created_at)
           OR (OLD.acknowledged_run_id IS NOT NULL AND NEW.acknowledged_run_id IS DISTINCT FROM
    OLD.acknowledged_run_id) THEN
            RAISE EXCEPTION 'publication command identity and native receipt are immutable';
        END IF;
    ELSIF TG_OP='UPDATE' AND NEW.kind='publication' THEN
        RAISE EXCEPTION 'another transport command cannot become publication';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER publication_intent_immutable BEFORE UPDATE OR DELETE ON temporal_dispatch_records
    FOR EACH ROW EXECUTE FUNCTION gridcrew_publication_intent_immutable();

CREATE FUNCTION gridcrew_publication_operation_intent() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT count(*) FROM temporal_dispatch_records WHERE tenant_id=NEW.tenant_id
        AND target_id=NEW.id AND actor_id=NEW.requested_by AND kind='publication')<>1 THEN
        RAISE EXCEPTION 'publication operation requires one original native start intent';
    END IF;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER publication_operation_native_intent AFTER INSERT ON
    employee_publication_operations
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
    gridcrew_publication_operation_intent();

CREATE FUNCTION gridcrew_publication_gate_source() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE o employee_publication_operations%ROWTYPE; r evaluation_results%ROWTYPE;
    b evaluation_results%ROWTYPE; previous uuid; source jsonb;
BEGIN
    IF NEW.decision='pending' THEN RETURN NEW; END IF;
    source:=NEW.source;
    SELECT * INTO o FROM employee_publication_operations WHERE tenant_id=NEW.tenant_id AND
    id=NEW.publication_operation_id;
    SELECT * INTO r FROM evaluation_results WHERE tenant_id=NEW.tenant_id
        AND id=(o.snapshot#>>'{request,evaluation_result_id}')::uuid;
    SELECT id INTO previous FROM employee_release_publications WHERE tenant_id=NEW.tenant_id
        AND employee_id=NEW.employee_id ORDER BY published_at DESC,id DESC LIMIT 1;
    IF o.id IS NULL OR r.id IS NULL OR NEW.created_by<>o.requested_by
       OR NOT EXISTS (SELECT 1 FROM digital_employees e JOIN positions p
           ON p.tenant_id=e.tenant_id AND p.id=e.position_id
           JOIN organizations g ON g.tenant_id=p.tenant_id AND g.id=p.organization_id
           WHERE e.tenant_id=NEW.tenant_id AND e.id=NEW.employee_id
           AND e.status='active' AND p.status='active' AND g.status='active')
       OR source->'reference' IS DISTINCT FROM o.snapshot->'reference'
       OR source->>'employee_id' IS DISTINCT FROM NEW.employee_id::text
       OR source->>'candidate_checksum' IS DISTINCT FROM NEW.candidate_checksum
       OR source->>'dependency_checksum' IS DISTINCT FROM NEW.dependency_checksum
       OR source#>'{evaluation,document}' IS DISTINCT FROM r.document
       OR source#>>'{evaluation,evidence_id}' IS DISTINCT FROM r.evidence_id::text
       OR source#>>'{evaluation,evidence_checksum}' IS DISTINCT FROM r.document_checksum
       OR r.run_id::text IS DISTINCT FROM o.snapshot#>>'{request,evaluation_run_id}'
       OR r.document#>>'{candidate,object_id}' IS DISTINCT FROM NEW.release_id::text
       OR r.document#>>'{candidate,checksum}' IS DISTINCT FROM NEW.candidate_checksum
       OR r.document->>'dependency_checksum' IS DISTINCT FROM NEW.dependency_checksum
       OR source->>'previous_publication_id' IS DISTINCT FROM previous::text
       OR jsonb_typeof(source->'native_run_id') IS DISTINCT FROM 'string'
       OR length(source->>'native_run_id') NOT BETWEEN 1 AND 64 THEN
        RAISE EXCEPTION 'publication gate requires its exact original result and operation';
    END IF;
    IF o.snapshot#>>'{request,baseline_result_id}' IS NOT NULL THEN
        SELECT * INTO b FROM evaluation_results WHERE tenant_id=NEW.tenant_id
            AND id=(o.snapshot#>>'{request,baseline_result_id}')::uuid;
        IF b.id IS NULL OR source#>'{comparison,baseline,document}' IS DISTINCT FROM b.document
           OR source#>>'{comparison,baseline,evidence_id}' IS DISTINCT FROM b.evidence_id::text
           OR source#>>'{comparison,baseline,evidence_checksum}' IS DISTINCT FROM
    b.document_checksum
           OR b.run_id::text IS DISTINCT FROM o.snapshot#>>'{request,baseline_run_id}' THEN
            RAISE EXCEPTION 'publication comparison requires its original baseline result';
        END IF;
    ELSIF source->>'comparison' IS NOT NULL THEN
        RAISE EXCEPTION 'publication cannot substitute an unrequested comparison';
    END IF;
    IF NEW.decision='passed' THEN
        IF r.status<>'passed' OR source->>'evaluation_freshness' IS DISTINCT FROM
    'same_as_current_sources'
           OR (SELECT count(*) FROM evaluation_case_results
               WHERE tenant_id=NEW.tenant_id AND result_id=r.id)<>180
           OR (SELECT count(*) FROM evaluation_round_results
               WHERE tenant_id=NEW.tenant_id AND result_id=r.id AND status='passed')<>3
           OR EXISTS (SELECT 1 FROM evaluation_case_results c,
               LATERAL jsonb_array_elements(c.body->'assertions') a
               WHERE c.tenant_id=NEW.tenant_id AND c.result_id=r.id AND
               (a->>'status'='unknown' OR (a->>'status'='failed' AND NOT
               (COALESCE(c.body->>'normal_routing_case','false')='true'
               AND a->>'key' IN ('disposition','skill_route')))))
           OR EXISTS (SELECT 1 FROM evaluation_round_results q
               WHERE q.tenant_id=NEW.tenant_id AND q.result_id=r.id AND
               (q.body#>>'{latency,status}' IS DISTINCT FROM 'passed'
               OR q.body#>>'{cost,known_actual_cases}' IS DISTINCT FROM '60'
               OR q.body#>>'{cost,unknown_actual_cases}' IS DISTINCT FROM '0')))
           OR source#>>'{funding,status}' IS DISTINCT FROM 'passed'
           OR source#>'{funding,reasons}' IS DISTINCT FROM '[]'::jsonb
           OR source#>>'{funding,candidate_checksum}' IS DISTINCT FROM NEW.candidate_checksum
           OR source#>>'{funding,tenant_id}' IS DISTINCT FROM NEW.tenant_id::text
           OR source#>>'{funding,release_id}' IS DISTINCT FROM NEW.release_id::text
           OR (previous IS NOT NULL AND source->>'comparison' IS NULL)
           OR (source->>'comparison' IS NOT NULL AND (
               source#>>'{comparison,comparison_status}' IS DISTINCT FROM 'no_observed_regression'
               OR source#>>'{comparison,baseline_freshness}' IS DISTINCT FROM
    'same_as_current_sources'
               OR source#>>'{comparison,candidate_freshness}' IS DISTINCT FROM
    'same_as_current_sources')) THEN
            RAISE EXCEPTION 'publication cannot promote a failed, unknown or stale source';
        END IF;
        PERFORM 1 FROM model_budget_pools WHERE profile_key='m3-acceptance-v1'
            AND tenant_id=NEW.tenant_id FOR UPDATE;
        IF NOT FOUND OR NOT EXISTS (SELECT 1 FROM model_budget_reservations WHERE
    tenant_id=NEW.tenant_id)
           OR EXISTS (SELECT 1 FROM model_budget_reservations WHERE tenant_id=NEW.tenant_id AND
    state NOT IN ('settled','released'))
           OR NOT EXISTS (SELECT 1 FROM model_budget_accounts WHERE tenant_id=NEW.tenant_id AND
    profile_key='m3-acceptance-v1' AND kind='total')
           OR NOT EXISTS (SELECT 1 FROM model_budget_accounts WHERE tenant_id=NEW.tenant_id AND
    profile_key='m3-acceptance-v1' AND kind='daily')
           OR EXISTS (SELECT 1 FROM model_budget_accounts a WHERE a.tenant_id=NEW.tenant_id
               AND a.profile_key='m3-acceptance-v1' AND a.kind IN ('total','daily')
               AND (a.held_amount<>0 OR a.settled_amount>a.limit_amount
               OR a.limit_amount>CASE WHEN a.kind='total' THEN 500 ELSE 100 END
               OR a.settled_amount<>(SELECT COALESCE(sum(s.amount),0)
                   FROM model_budget_reservation_accounts l JOIN model_budget_settlements s
                   ON s.tenant_id=l.tenant_id AND s.reservation_id=l.reservation_id
                   WHERE l.tenant_id=a.tenant_id AND l.account_id=a.id AND s.kind IN
    ('primary','additional')))) THEN
            RAISE EXCEPTION 'publication requires its actual resolved shared funding ledger';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER publication_gate_source BEFORE INSERT ON evaluation_gate_decisions
    FOR EACH ROW EXECUTE FUNCTION gridcrew_publication_gate_source();

CREATE FUNCTION gridcrew_publication_operation_binding() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM evaluation_gate_decisions g JOIN employee_publication_operations o
        ON o.tenant_id=g.tenant_id AND o.id=g.publication_operation_id
        WHERE g.tenant_id=NEW.tenant_id AND g.id=NEW.evaluation_gate_id
        AND o.id=NEW.operation_id AND o.request_checksum=NEW.request_hash
        AND o.requested_by=NEW.published_by AND g.decision='passed') THEN
        RAISE EXCEPTION 'publication fact requires its original native operation and passed gate';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER publication_operation_binding BEFORE INSERT ON employee_release_publications
    FOR EACH ROW EXECUTE FUNCTION gridcrew_publication_operation_binding();

CREATE FUNCTION gridcrew_publication_atomic_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE action_name text;
BEGIN
    IF NEW.decision='pending' THEN RETURN NEW; END IF;
    action_name:=CASE WHEN NEW.decision='passed' THEN 'employee_release:published'
        ELSE 'employee_release:publication_blocked' END;
    IF (NEW.decision='passed') IS DISTINCT FROM EXISTS (
        SELECT 1 FROM employee_release_publications WHERE tenant_id=NEW.tenant_id
        AND evaluation_gate_id=NEW.id AND operation_id=NEW.publication_operation_id)
       OR NOT EXISTS (SELECT 1 FROM audit_events a JOIN outbox_events e
           ON e.tenant_id=a.tenant_id AND e.payload->'result'=a.after_summary
           WHERE a.tenant_id=NEW.tenant_id AND a.object_id=NEW.publication_operation_id
           AND a.object_type='employee_publication_operation' AND a.action=action_name
           AND a.after_summary->>'proof_checksum'=NEW.source_checksum
           AND a.after_summary->>'gate_id'=NEW.id::text
           AND e.aggregate_id=NEW.publication_operation_id
           AND e.aggregate_type='employee_publication_operation'
           AND
    e.idempotency_key='employee-publication-complete:'||NEW.publication_operation_id::text) THEN
        RAISE EXCEPTION 'publication gate, fact, audit and Outbox must commit atomically';
    END IF;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER publication_atomic_receipt AFTER INSERT ON evaluation_gate_decisions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
    gridcrew_publication_atomic_receipt();

DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gridcrew') THEN
        GRANT SELECT,INSERT ON employee_publication_operations TO gridcrew;
        REVOKE UPDATE,DELETE ON employee_publication_operations FROM gridcrew;
        GRANT INSERT ON evaluation_gate_decisions,employee_release_publications TO gridcrew;
        REVOKE UPDATE,DELETE ON evaluation_gate_decisions,employee_release_publications FROM
    gridcrew;
    END IF;
END $$;
"""

DOWNGRADE_DDL = r"""
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM employee_publication_operations)
       OR EXISTS (SELECT 1 FROM evaluation_gate_decisions WHERE decision<>'pending')
       OR EXISTS (SELECT 1 FROM temporal_dispatch_records WHERE kind='publication') THEN
        RAISE EXCEPTION 'publication history exists; use a forward repair';
    END IF;
END $$;
DROP TRIGGER publication_operation_binding ON employee_release_publications;
DROP FUNCTION gridcrew_publication_operation_binding();
DROP TRIGGER publication_atomic_receipt ON evaluation_gate_decisions;
DROP FUNCTION gridcrew_publication_atomic_receipt();
DROP TRIGGER publication_gate_source ON evaluation_gate_decisions;
DROP FUNCTION gridcrew_publication_gate_source();
DROP TRIGGER publication_operation_native_intent ON employee_publication_operations;
DROP FUNCTION gridcrew_publication_operation_intent();
DROP TRIGGER publication_intent_immutable ON temporal_dispatch_records;
DROP FUNCTION gridcrew_publication_intent_immutable();
DROP TRIGGER publication_intent_source ON temporal_dispatch_records;
DROP FUNCTION gridcrew_publication_intent_source();
DROP INDEX uq_temporal_publication_operation;
ALTER TABLE temporal_dispatch_records DROP CONSTRAINT ck_temporal_dispatch_kind;
ALTER TABLE temporal_dispatch_records ADD CONSTRAINT ck_temporal_dispatch_kind
    CHECK (kind IN ('start','update','signal','schedule_control','evaluation'));
ALTER TABLE evaluation_gate_decisions DROP CONSTRAINT ck_evaluation_gate_publication_source;
ALTER TABLE evaluation_gate_decisions DROP CONSTRAINT uq_evaluation_gate_publication_operation;
ALTER TABLE evaluation_gate_decisions DROP CONSTRAINT fk_evaluation_gate_publication_operation;
ALTER TABLE evaluation_gate_decisions DROP COLUMN source_checksum;
ALTER TABLE evaluation_gate_decisions DROP COLUMN source;
ALTER TABLE evaluation_gate_decisions DROP COLUMN publication_operation_id;
ALTER TABLE evaluation_gate_decisions ADD CONSTRAINT ck_evaluation_gate_closed_s1 CHECK
    (decision='pending');
DROP TABLE employee_publication_operations;
DROP FUNCTION gridcrew_publication_operation_source();
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gridcrew') THEN
        REVOKE INSERT ON evaluation_gate_decisions,employee_release_publications FROM gridcrew;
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
