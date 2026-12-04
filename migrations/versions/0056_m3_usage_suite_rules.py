"""Admit the approved usage-based suite profile with its exact scoring source."""

from typing import Any

from alembic import context, op

revision = "0056_m3_usage_suite_rules"
down_revision = "0055_m3_immutable_source_locks"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE OR REPLACE FUNCTION gridcrew_suite_version_guard() RETURNS trigger LANGUAGE plpgsql AS $$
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
        OR (
            (NEW.snapshot->'rules'->>'profile' = 'gridcrew.m3.evaluation.rules.v1'
                AND COALESCE(NEW.snapshot->'model_settings'->>'input_verification',
                    'complete_chat_count_v1') <> 'observed_usage_reference_v2'
                AND NEW.snapshot->'rules'->>'scoring_code_checksum' =
                    'b8557f81b42451ae6f11e1b923705621a33f44021e9bb3487bcd5d692176ecb7')
            OR (NEW.snapshot->'rules'->>'profile' = 'gridcrew.m3.evaluation.rules.v2'
                AND NEW.snapshot->'rules'->>'scoring_code_checksum' =
                    'd02c0020fcd332394c2ddde873889b7368faf0eb7989698c6a5e2d7c507dca0d'
                AND NEW.snapshot->'model_settings'->>'input_verification' =
                    'observed_usage_reference_v2')
        ) IS NOT TRUE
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
"""

DOWNGRADE = r"""
CREATE OR REPLACE FUNCTION gridcrew_suite_version_guard() RETURNS trigger LANGUAGE plpgsql AS $$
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
"""


def _execute(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
    else:
        connection: Any = op.get_bind().connection
        connection.run_async(lambda conn: conn.execute(sql))


def upgrade() -> None:
    _execute(UPGRADE)


def downgrade() -> None:
    _execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM suite_versions
            WHERE snapshot->'rules'->>'profile'='gridcrew.m3.evaluation.rules.v2') THEN
            RAISE EXCEPTION 'usage-based suite history prevents downgrade' USING ERRCODE='23514';
        END IF;
    END $$;
    """)
    _execute(DOWNGRADE)
