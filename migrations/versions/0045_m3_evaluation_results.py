"""Append-only complete evaluation observations; publication remains closed."""

from typing import Any

from alembic import context, op

revision = "0045_m3_evaluation_results"
down_revision = "0044_m3_task_agent_delivery"
branch_labels = None
depends_on = None

DDL = r"""
ALTER TABLE evaluation_runs ADD CONSTRAINT uq_evaluation_run_scope UNIQUE
    (tenant_id,organization_id,workspace_id,id);
ALTER TABLE evaluation_case_tasks ADD CONSTRAINT uq_case_task_result_source UNIQUE
    (tenant_id,run_id,round_number,case_id,task_id);
CREATE TABLE evaluation_results (
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    organization_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    run_id UUID NOT NULL,
    run_checksum VARCHAR(64) NOT NULL,
    journal_collection_id UUID NOT NULL,
    request_key VARCHAR(128) NOT NULL,
    request_hash VARCHAR(64) NOT NULL,
    result_checksum VARCHAR(64) NOT NULL,
    document_checksum VARCHAR(64) NOT NULL,
    document JSONB NOT NULL,
    summary JSONB NOT NULL,
    status VARCHAR(16) NOT NULL,
    publication_qualification VARCHAR(32) NOT NULL,
    evidence_id UUID NOT NULL,
    created_by UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_evaluation_result_tenant UNIQUE (tenant_id, id),
    CONSTRAINT uq_evaluation_result_run UNIQUE (tenant_id, id, run_id),
    CONSTRAINT uq_evaluation_result_request UNIQUE (tenant_id, created_by, request_key),
    CONSTRAINT fk_evaluation_result_run FOREIGN KEY(tenant_id, organization_id, workspace_id,
        run_id)
        REFERENCES evaluation_runs (tenant_id, organization_id, workspace_id, id),
    CONSTRAINT fk_evaluation_result_creator FOREIGN KEY(tenant_id, created_by) REFERENCES
        tenant_memberships (tenant_id, principal_id),
    CONSTRAINT fk_evaluation_result_evidence FOREIGN KEY(tenant_id, evidence_id) REFERENCES
        evidence
        (tenant_id, id) DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT ck_evaluation_result_status CHECK (status IN ('passed','failed','unknown') AND
        publication_qualification='not_issued'),
    CONSTRAINT ck_evaluation_result_checksums CHECK (run_checksum ~ '^[0-9a-f]{64}$' AND
        request_hash
        ~ '^[0-9a-f]{64}$' AND result_checksum ~ '^[0-9a-f]{64}$' AND document_checksum ~
        '^[0-9a-f]{64}$'),
    CONSTRAINT ck_evaluation_result_documents CHECK (jsonb_typeof(document)='object' AND
        octet_length(document::text)<=16384 AND jsonb_typeof(summary)='object' AND
        octet_length(summary::text)<=262144)
);
CREATE TABLE evaluation_case_results (
    tenant_id UUID NOT NULL,
    result_id UUID NOT NULL,
    run_id UUID NOT NULL,
    round_number INTEGER NOT NULL,
    case_id VARCHAR(64) NOT NULL,
    task_id UUID NOT NULL,
    body JSONB NOT NULL,
    checksum VARCHAR(64) NOT NULL,
    status VARCHAR(16) NOT NULL,
    PRIMARY KEY (tenant_id, result_id, round_number, case_id),
    CONSTRAINT fk_evaluation_case_result_collection FOREIGN KEY(tenant_id, result_id, run_id)
        REFERENCES evaluation_results (tenant_id, id, run_id),
    CONSTRAINT fk_evaluation_case_result_assignment FOREIGN KEY(tenant_id, run_id, round_number,
        case_id, task_id) REFERENCES evaluation_case_tasks (tenant_id, run_id, round_number,
            case_id,
        task_id),
    CONSTRAINT ck_evaluation_case_result_identity CHECK (round_number BETWEEN 1 AND 3 AND
        checksum ~
        '^[0-9a-f]{64}$' AND status IN ('passed','failed','unknown')),
    CONSTRAINT ck_evaluation_case_result_body CHECK (jsonb_typeof(body)='object' AND
        octet_length(body::text)<=65536)
);
CREATE TABLE evaluation_round_results (
    tenant_id UUID NOT NULL,
    result_id UUID NOT NULL,
    run_id UUID NOT NULL,
    round_number INTEGER NOT NULL,
    body JSONB NOT NULL,
    checksum VARCHAR(64) NOT NULL,
    status VARCHAR(16) NOT NULL,
    PRIMARY KEY (tenant_id, result_id, round_number),
    CONSTRAINT fk_evaluation_round_result_collection FOREIGN KEY(tenant_id, result_id, run_id)
        REFERENCES evaluation_results (tenant_id, id, run_id),
    CONSTRAINT fk_evaluation_round_result_assignment FOREIGN KEY(tenant_id, run_id, round_number)
        REFERENCES evaluation_rounds (tenant_id, run_id, round_number),
    CONSTRAINT ck_evaluation_round_result_identity CHECK (round_number BETWEEN 1 AND 3 AND
        checksum ~
        '^[0-9a-f]{64}$' AND status IN ('passed','failed','unknown')),
    CONSTRAINT ck_evaluation_round_result_body CHECK (jsonb_typeof(body)='object' AND
        octet_length(body::text)<=65536)
);
"""

GRAPH_DDL = r"""
CREATE FUNCTION gridcrew_evaluation_result_graph() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    r evaluation_results%ROWTYPE;
    original evaluation_runs%ROWTYPE;
    proof evidence%ROWTYPE;
    closing evidence%ROWTYPE;
    identity uuid;
BEGIN
    IF TG_TABLE_NAME='evidence' THEN
        IF NEW.source_kind<>'evaluation_judgment_v1' THEN RETURN NEW; END IF;
        identity := (NEW.verification_details->>'result_id')::uuid;
    ELSIF TG_TABLE_NAME='evaluation_results' THEN identity := NEW.id;
    ELSE identity := NEW.result_id;
    END IF;
    SELECT * INTO r FROM evaluation_results WHERE (tenant_id,id)=(NEW.tenant_id,identity);
    SELECT * INTO original FROM evaluation_runs WHERE (tenant_id,id)=(NEW.tenant_id,r.run_id);
    SELECT * INTO proof FROM evidence WHERE (tenant_id,id)=(NEW.tenant_id,r.evidence_id);
    SELECT * INTO closing FROM evidence WHERE tenant_id=NEW.tenant_id
        AND source_kind='evaluation_journal_closing_v1' AND
            request_id=r.journal_collection_id::text;
    IF r.id IS NULL OR original.id IS NULL OR proof.id IS NULL OR closing.id IS NULL
       OR (original.organization_id,original.workspace_id,original.checksum) IS DISTINCT FROM
          (r.organization_id,r.workspace_id,r.run_checksum)
       OR r.request_key IS DISTINCT FROM btrim(r.request_key) OR length(r.request_key)<1
       OR r.document->>'profile' IS DISTINCT FROM 'gridcrew.evaluation.result.v1'
       OR r.document->>'result_id' IS DISTINCT FROM r.id::text
       OR r.document->>'run_id' IS DISTINCT FROM r.run_id::text
       OR r.document->>'run_checksum' IS DISTINCT FROM r.run_checksum
       OR r.document->>'journal_collection_id' IS DISTINCT FROM r.journal_collection_id::text
       OR r.document->>'result_checksum' IS DISTINCT FROM r.result_checksum
       OR r.document->>'status' IS DISTINCT FROM r.status
       OR r.document->>'created_by' IS DISTINCT FROM r.created_by::text
       OR r.document->'scope' IS DISTINCT FROM original.snapshot->'scope'
       OR r.document->'candidate' IS DISTINCT FROM original.snapshot->'candidate'
       OR r.document->'dataset' IS DISTINCT FROM original.snapshot->'dataset'
       OR r.document->'suite_id' IS DISTINCT FROM original.snapshot->'suite_id'
       OR r.document->'suite_version' IS DISTINCT FROM original.snapshot->'suite_version'
       OR r.document->'suite_checksum' IS DISTINCT FROM original.snapshot->'suite_checksum'
       OR r.document->'dependency_checksum' IS DISTINCT FROM
           original.snapshot->'dependency_checksum'
       OR r.document->'configuration_checksum' IS DISTINCT FROM
           original.snapshot->'configuration_checksum'
       OR r.document->>'global_budget_verification' IS DISTINCT FROM 'not_established'
       OR r.document->>'publication_qualification' IS DISTINCT FROM 'not_issued'
       OR (r.document->>'created_at')::timestamptz IS DISTINCT FROM r.created_at
       OR ((r.document->>'collection_started_at')::timestamptz <=
               (r.document->>'observed_at')::timestamptz AND
               (r.document->>'observed_at')::timestamptz <= r.created_at) IS DISTINCT FROM TRUE
       OR coalesce(r.document->>'verifier_checksum','') !~ '^[0-9a-f]{64}$'
       OR coalesce(r.document->>'rules_checksum','') !~ '^[0-9a-f]{64}$'
       OR r.summary->>'run_id' IS DISTINCT FROM r.run_id::text
       OR r.summary->>'run_checksum' IS DISTINCT FROM r.run_checksum
       OR r.summary->>'status' IS DISTINCT FROM r.status
       OR r.summary->>'verifier_checksum' IS DISTINCT FROM r.document->>'verifier_checksum'
       OR r.summary->>'global_budget_verification' IS DISTINCT FROM 'not_established'
       OR r.summary->>'publication_qualification' IS DISTINCT FROM 'not_issued'
       OR (proof.organization_id,proof.workspace_id,proof.actor_id) IS DISTINCT FROM
          (r.organization_id,r.workspace_id,r.created_by)
       OR proof.source_kind IS DISTINCT FROM 'evaluation_judgment_v1'
       OR proof.source IS DISTINCT FROM 'gridcrew.evaluation.judgment.v1'
       OR proof.verification_status IS DISTINCT FROM 'verified' OR proof.schema_version<>1
       OR proof.request_id IS DISTINCT FROM r.id::text
       OR proof.service_or_model_version IS DISTINCT FROM r.document->>'verifier_checksum'
       OR proof.data_time IS DISTINCT FROM r.created_at OR proof.created_at IS DISTINCT FROM
           r.created_at
       OR proof.checksum IS DISTINCT FROM r.document_checksum
       OR proof.verification_details IS DISTINCT FROM r.document
       OR closing.verification_status IS DISTINCT FROM 'verified'
       OR (closing.organization_id,closing.workspace_id) IS DISTINCT FROM
           (r.organization_id,r.workspace_id)
       OR closing.verification_details->'receipt'->>'run_id' IS DISTINCT FROM r.run_id::text
       OR closing.verification_details->'receipt'->>'run_checksum' IS DISTINCT FROM r.run_checksum
       OR closing.verification_details->'receipt'->>'collection_id' IS DISTINCT FROM
           r.journal_collection_id::text
       OR (SELECT count(*) FROM evaluation_case_results WHERE
           (tenant_id,result_id)=(r.tenant_id,r.id))<>180
       OR (SELECT count(*) FROM evaluation_round_results WHERE
           (tenant_id,result_id)=(r.tenant_id,r.id))<>3
       OR EXISTS (SELECT 1 FROM evaluation_case_results c WHERE
           (c.tenant_id,c.result_id)=(r.tenant_id,r.id) AND (
          c.body->>'run_id' IS DISTINCT FROM r.run_id::text OR c.body->>'run_checksum' IS DISTINCT
              FROM r.run_checksum
          OR c.body->>'round_number' IS DISTINCT FROM c.round_number::text
          OR c.body->>'case_id' IS DISTINCT FROM c.case_id OR c.body->>'task_id' IS DISTINCT FROM
              c.task_id::text
          OR c.body->>'verifier_checksum' IS DISTINCT FROM r.document->>'verifier_checksum'
          OR c.body->>'status' IS DISTINCT FROM c.status
          OR c.body->>'publication_qualification' IS DISTINCT FROM 'not_issued'))
       OR EXISTS (SELECT 1 FROM evaluation_round_results v WHERE
           (v.tenant_id,v.result_id)=(r.tenant_id,r.id) AND (
          v.body->>'round_number' IS DISTINCT FROM v.round_number::text OR v.body->>'status' IS
              DISTINCT FROM v.status
          OR (SELECT count(*) FROM evaluation_case_results c WHERE
              (c.tenant_id,c.result_id,c.round_number)=(v.tenant_id,v.result_id,v.round_number))<>60))
       OR NOT EXISTS (SELECT 1 FROM outbox_events o WHERE
           (o.tenant_id,o.aggregate_id,o.aggregate_type)=
          (r.tenant_id,r.id,'evaluation_result') AND o.payload->'result'->'document'=r.document)
       OR NOT EXISTS (SELECT 1 FROM outbox_events o WHERE
           (o.tenant_id,o.aggregate_id,o.aggregate_type)=
          (r.tenant_id,r.evidence_id,'evidence'))
    THEN RAISE EXCEPTION 'evaluation result requires complete original cohort and protected atomic
        proof';
    END IF;
    RETURN NEW;
END $$;

CREATE CONSTRAINT TRIGGER evaluation_result_graph AFTER INSERT ON evaluation_results
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
        gridcrew_evaluation_result_graph();
CREATE CONSTRAINT TRIGGER evaluation_case_result_graph AFTER INSERT ON evaluation_case_results
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
        gridcrew_evaluation_result_graph();
CREATE CONSTRAINT TRIGGER evaluation_round_result_graph AFTER INSERT ON evaluation_round_results
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
        gridcrew_evaluation_result_graph();
CREATE CONSTRAINT TRIGGER evaluation_result_evidence_graph AFTER INSERT ON evidence
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
        gridcrew_evaluation_result_graph();

CREATE TRIGGER evaluation_result_immutable BEFORE UPDATE OR DELETE ON evaluation_results
    FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();
CREATE TRIGGER evaluation_case_result_immutable BEFORE UPDATE OR DELETE ON evaluation_case_results
    FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();
CREATE TRIGGER evaluation_round_result_immutable BEFORE UPDATE OR DELETE ON
    evaluation_round_results
    FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

CREATE FUNCTION gridcrew_evaluation_result_evidence_immutable() RETURNS trigger LANGUAGE plpgsql
    AS $$
BEGIN
    IF OLD.source_kind='evaluation_judgment_v1' OR
       (TG_OP='UPDATE' AND NEW.source_kind='evaluation_judgment_v1') THEN
        RAISE EXCEPTION 'evaluation judgment Evidence is append-only';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER evaluation_result_evidence_immutable BEFORE UPDATE OR DELETE ON evidence
    FOR EACH ROW EXECUTE FUNCTION gridcrew_evaluation_result_evidence_immutable();
"""

DOWNGRADE_DDL = r"""
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM evaluation_results) OR EXISTS (
       SELECT 1 FROM evidence WHERE source_kind='evaluation_judgment_v1') THEN
        RAISE EXCEPTION 'evaluation result history exists; use a forward repair';
    END IF;
END $$;
DROP TRIGGER evaluation_result_evidence_graph ON evidence;
DROP TRIGGER evaluation_result_evidence_immutable ON evidence;
DROP FUNCTION gridcrew_evaluation_result_evidence_immutable();
DROP TABLE evaluation_case_results;
DROP TABLE evaluation_round_results;
DROP TABLE evaluation_results;
DROP FUNCTION gridcrew_evaluation_result_graph();
ALTER TABLE evaluation_case_tasks DROP CONSTRAINT uq_case_task_result_source;
ALTER TABLE evaluation_runs DROP CONSTRAINT uq_evaluation_run_scope;
"""


def _execute(ddl: str) -> None:
    if context.is_offline_mode():
        op.execute(ddl)
    else:

        async def run(connection: Any) -> None:
            await connection.execute(ddl)

        op.get_bind().connection.run_async(run)


def upgrade() -> None:
    _execute(DDL + GRAPH_DDL)


def downgrade() -> None:
    _execute(DOWNGRADE_DDL)
