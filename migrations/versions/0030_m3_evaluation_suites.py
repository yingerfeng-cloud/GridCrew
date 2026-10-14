"""Versioned suite configuration, exact dependency FKs and immutable rules; no run state."""

from typing import Any

from alembic import context, op

revision = "0030_m3_evaluation_suites"
down_revision = "0029_m3_evaluation_datasets"
branch_labels = None
depends_on = None

DDL = """
CREATE TABLE evaluation_suites (
    id UUID PRIMARY KEY, tenant_id UUID NOT NULL, organization_id UUID NOT NULL,
    workspace_id UUID NOT NULL, owner_principal_id UUID NOT NULL,
    business_key VARCHAR(128) NOT NULL, name VARCHAR(256) NOT NULL,
    status VARCHAR(16) NOT NULL, current_version INTEGER NOT NULL,
    CONSTRAINT uq_evaluation_suite_tenant UNIQUE (tenant_id,id),
    CONSTRAINT uq_evaluation_suite_key UNIQUE (tenant_id,business_key),
    CONSTRAINT fk_evaluation_suite_workspace FOREIGN KEY (tenant_id,organization_id,workspace_id)
        REFERENCES workspaces (tenant_id,organization_id,id),
    CONSTRAINT fk_evaluation_suite_owner FOREIGN KEY (tenant_id,owner_principal_id)
        REFERENCES tenant_memberships (tenant_id,principal_id),
    CONSTRAINT ck_evaluation_suite_state CHECK (status IN ('active','disabled')
        AND current_version>=1)
);
CREATE TABLE suite_versions (
    tenant_id UUID NOT NULL, suite_id UUID NOT NULL, version INTEGER NOT NULL,
    dataset_id UUID NOT NULL, dataset_version INTEGER NOT NULL,
    model_policy_id UUID NOT NULL, model_policy_version INTEGER NOT NULL,
    autonomy_policy_id UUID NOT NULL, autonomy_policy_version INTEGER NOT NULL,
    snapshot JSONB NOT NULL, checksum VARCHAR(64) NOT NULL,
    created_by UUID NOT NULL, created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id,suite_id,version),
    CONSTRAINT fk_suite_version_object FOREIGN KEY (tenant_id,suite_id)
        REFERENCES evaluation_suites (tenant_id,id),
    CONSTRAINT fk_suite_version_creator FOREIGN KEY (tenant_id,created_by)
        REFERENCES tenant_memberships (tenant_id,principal_id),
    CONSTRAINT fk_suite_version_dataset FOREIGN KEY (tenant_id,dataset_id,dataset_version)
        REFERENCES dataset_versions (tenant_id,dataset_id,version),
    CONSTRAINT fk_suite_version_model FOREIGN KEY (tenant_id,model_policy_id,model_policy_version)
        REFERENCES model_policy_versions (tenant_id,object_id,version),
    CONSTRAINT fk_suite_version_autonomy FOREIGN KEY
        (tenant_id,autonomy_policy_id,autonomy_policy_version)
        REFERENCES autonomy_policy_versions (tenant_id,object_id,version),
    CONSTRAINT ck_suite_version_snapshot CHECK (version>=1 AND checksum ~ '^[0-9a-f]{64}$'
        AND jsonb_typeof(snapshot)='object' AND octet_length(snapshot::text)<=32768)
);
ALTER TABLE evaluation_suites ADD CONSTRAINT fk_evaluation_suite_current
    FOREIGN KEY (tenant_id,id,current_version) REFERENCES suite_versions
    (tenant_id,suite_id,version)
    DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE suite_environments (
    tenant_id UUID NOT NULL, suite_id UUID NOT NULL, suite_version INTEGER NOT NULL,
    environment_id UUID NOT NULL, environment_version INTEGER NOT NULL,
    PRIMARY KEY (tenant_id,suite_id,suite_version,environment_id,environment_version),
    CONSTRAINT fk_suite_environment_suite FOREIGN KEY (tenant_id,suite_id,suite_version)
        REFERENCES suite_versions (tenant_id,suite_id,version),
    CONSTRAINT fk_suite_environment_binding FOREIGN KEY
        (tenant_id,environment_id,environment_version)
        REFERENCES connector_environment_bindings (tenant_id,object_id,version)
);
CREATE FUNCTION gridcrew_suite_version_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'suite versions are immutable' USING ERRCODE='23514';
    END IF;
    IF NEW.snapshot->>'suite_id' IS DISTINCT FROM NEW.suite_id::text
        OR NEW.snapshot->>'tenant_id' IS DISTINCT FROM NEW.tenant_id::text
        OR NEW.snapshot->>'version' IS DISTINCT FROM NEW.version::text
        OR NEW.snapshot->>'qualification' IS DISTINCT FROM
            'configuration_registered_runtime_validation_pending'
        OR NEW.snapshot->'rules'->>'candidate_expectations_checksum' IS DISTINCT FROM
            'c6cf0f381623295b7dc80faabedd75e6fc64d583dc79a13a94fa343462615378'
        OR NEW.snapshot->'rules'->>'profile' IS DISTINCT FROM 'gridcrew.m3.evaluation.rules.v1'
        OR NEW.snapshot->'rules'->>'scoring_code_checksum' IS DISTINCT FROM
            'b8557f81b42451ae6f11e1b923705621a33f44021e9bb3487bcd5d692176ecb7'
        OR NEW.snapshot->'rules'->>'position_case_count' IS DISTINCT FROM '20'
        OR NEW.snapshot->'rules'->>'normal_cases_per_candidate_round' IS DISTINCT FROM '10'
        OR NEW.snapshot->'rules'->>'decision_p95_seconds' IS DISTINCT FROM '30'
        OR NEW.snapshot->'rules'->>'normal_case_p95_seconds' IS DISTINCT FROM '90'
        OR NEW.snapshot->'rules'->>'automatic_case_hard_cap_seconds' IS DISTINCT FROM '300'
        OR NEW.snapshot->'rules'->>'position_slice_budget_micros' IS DISTINCT FROM '20000000'
        OR COALESCE(NEW.snapshot->'definition'->>'candidate_position_key','') NOT IN
            ('source_cite','file_verify','delivery_review')
        OR NEW.snapshot->'rules'->>'case_count' IS DISTINCT FROM '60'
        OR NEW.snapshot->'rules'->>'complete_rounds' IS DISTINCT FROM '3'
        OR NEW.snapshot->'rules'->>'minimum_correct_routing' IS DISTINCT FROM '9'
        OR NEW.snapshot->'rules'->>'hard_gate_failure_limit' IS DISTINCT FROM '0'
        OR NEW.snapshot->'rules'->>'invalid_output_execution_limit' IS DISTINCT FROM '0'
        OR NOT EXISTS (
            SELECT 1 FROM evaluation_suites s
            JOIN dataset_versions d ON d.tenant_id=s.tenant_id AND d.dataset_id=NEW.dataset_id
                AND d.version=NEW.dataset_version
            JOIN model_policy_versions m ON m.tenant_id=s.tenant_id
                AND m.object_id=NEW.model_policy_id AND m.version=NEW.model_policy_version
            JOIN autonomy_policy_versions a ON a.tenant_id=s.tenant_id
                AND a.object_id=NEW.autonomy_policy_id AND a.version=NEW.autonomy_policy_version
            WHERE s.tenant_id=NEW.tenant_id AND s.id=NEW.suite_id
                AND NEW.snapshot->>'organization_id'=s.organization_id::text
                AND NEW.snapshot->>'workspace_id'=s.workspace_id::text
                AND d.snapshot->>'workspace_id'=s.workspace_id::text
                AND NEW.snapshot->'definition'->'dataset'->>'dataset_id'=d.dataset_id::text
                AND NEW.snapshot->'definition'->'dataset'->>'version'=d.version::text
                AND NEW.snapshot->'definition'->'dataset'->>'checksum'=d.checksum
                AND NEW.snapshot->'definition'->'model_policy'->>'object_id'=m.object_id::text
                AND NEW.snapshot->'definition'->'model_policy'->>'version'=m.version::text
                AND NEW.snapshot->'definition'->'model_policy'->>'checksum'=m.checksum
                AND NEW.snapshot->'definition'->'model_policy'->'scope'=m.snapshot->'scope'
                AND NEW.snapshot->'definition'->'autonomy_policy'->>'object_id'=a.object_id::text
                AND NEW.snapshot->'definition'->'autonomy_policy'->>'version'=a.version::text
                AND NEW.snapshot->'definition'->'autonomy_policy'->>'checksum'=a.checksum
                AND NEW.snapshot->'definition'->'autonomy_policy'->'scope'=a.snapshot->'scope'
                AND (m.snapshot->'scope'->>'organization_id' IS NULL
                    OR m.snapshot->'scope'->>'organization_id'=s.organization_id::text)
                AND (m.snapshot->'scope'->>'workspace_id' IS NULL
                    OR m.snapshot->'scope'->>'workspace_id'=s.workspace_id::text)
                AND (a.snapshot->'scope'->>'organization_id' IS NULL
                    OR a.snapshot->'scope'->>'organization_id'=s.organization_id::text)
                AND (a.snapshot->'scope'->>'workspace_id' IS NULL
                    OR a.snapshot->'scope'->>'workspace_id'=s.workspace_id::text)
                AND NEW.snapshot->'model_settings'=m.snapshot->'definition'
                AND NEW.snapshot->'autonomy_settings'=a.snapshot->'definition'
        ) THEN
        RAISE EXCEPTION 'suite identity, rules or exact policy/dataset mismatch'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_suite_version_guard BEFORE INSERT OR UPDATE OR DELETE ON suite_versions
    FOR EACH ROW EXECUTE FUNCTION gridcrew_suite_version_guard();
CREATE FUNCTION gridcrew_suite_environment_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'suite environments are immutable' USING ERRCODE='23514';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM suite_versions v JOIN connector_environment_bindings e
            ON e.tenant_id=v.tenant_id AND e.object_id=NEW.environment_id
            AND e.version=NEW.environment_version
        CROSS JOIN LATERAL jsonb_array_elements(v.snapshot->'definition'->'environments') ref
        WHERE v.tenant_id=NEW.tenant_id AND v.suite_id=NEW.suite_id AND v.version=NEW.suite_version
            AND ref->>'object_id'=e.object_id::text AND ref->>'version'=e.version::text
            AND ref->>'checksum'=e.checksum AND ref->'scope'=e.snapshot->'scope'
            AND (e.snapshot->'scope'->>'organization_id' IS NULL
                OR e.snapshot->'scope'->>'organization_id'=v.snapshot->>'organization_id')
            AND (e.snapshot->'scope'->>'workspace_id' IS NULL
                OR e.snapshot->'scope'->>'workspace_id'=v.snapshot->>'workspace_id')
    ) THEN
        RAISE EXCEPTION 'suite environment version or scope mismatch' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_suite_environment_guard BEFORE INSERT OR UPDATE OR DELETE ON suite_environments
    FOR EACH ROW EXECUTE FUNCTION gridcrew_suite_environment_guard();
CREATE FUNCTION gridcrew_suite_environment_count_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT count(*) FROM suite_environments e WHERE e.tenant_id=NEW.tenant_id
        AND e.suite_id=NEW.suite_id AND e.suite_version=NEW.version)
        <> jsonb_array_length(NEW.snapshot->'definition'->'environments')
        OR NOT EXISTS (SELECT 1 FROM suite_environments e WHERE e.tenant_id=NEW.tenant_id
            AND e.suite_id=NEW.suite_id AND e.suite_version=NEW.version)
        OR EXISTS (
            SELECT 1 FROM dataset_fixtures f
            JOIN connector_source_registrations r ON r.tenant_id=f.tenant_id
                AND r.id=f.source_registration_id
            JOIN connector_source_reads source ON source.tenant_id=r.tenant_id
                AND source.id=r.source_read_id
            WHERE f.tenant_id=NEW.tenant_id AND f.dataset_id=NEW.dataset_id
                AND f.dataset_version=NEW.dataset_version
                AND NOT EXISTS (SELECT 1 FROM suite_environments e
                    WHERE e.tenant_id=NEW.tenant_id AND e.suite_id=NEW.suite_id
                        AND e.suite_version=NEW.version
                        AND e.environment_id=source.environment_id
                        AND e.environment_version=source.environment_version)
        ) THEN
        RAISE EXCEPTION 'suite environment manifest is incomplete' USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_suite_environment_count_guard AFTER INSERT ON suite_versions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION gridcrew_suite_environment_count_guard();
CREATE FUNCTION gridcrew_suite_object_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='DELETE' THEN
        RAISE EXCEPTION 'suite history cannot be deleted' USING ERRCODE='23514';
    END IF;
    IF (OLD.id,OLD.tenant_id,OLD.organization_id,OLD.workspace_id,OLD.owner_principal_id,
        OLD.business_key,OLD.name) IS DISTINCT FROM
        (NEW.id,NEW.tenant_id,NEW.organization_id,NEW.workspace_id,NEW.owner_principal_id,
        NEW.business_key,NEW.name)
        OR NEW.current_version NOT IN (OLD.current_version,OLD.current_version+1) THEN
        RAISE EXCEPTION 'suite identity or version progression cannot change'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_suite_object_guard BEFORE UPDATE OR DELETE ON evaluation_suites
    FOR EACH ROW EXECUTE FUNCTION gridcrew_suite_object_guard();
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
        IF EXISTS (SELECT 1 FROM evaluation_suites) THEN
            RAISE EXCEPTION 'suite history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    ALTER TABLE evaluation_suites DROP CONSTRAINT fk_evaluation_suite_current;
    DROP TABLE suite_environments; DROP TABLE suite_versions; DROP TABLE evaluation_suites;
    DROP FUNCTION gridcrew_suite_object_guard(); DROP FUNCTION gridcrew_suite_version_guard();
    DROP FUNCTION gridcrew_suite_environment_guard();
    DROP FUNCTION gridcrew_suite_environment_count_guard();
    """)
