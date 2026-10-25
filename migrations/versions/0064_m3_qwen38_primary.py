"""Admit the explicitly authorized primary without rewriting older calibration history."""

from importlib import import_module

revision = "0064_m3_qwen38_primary"
down_revision = "0063_m3_guided_prompt_suite"
branch_labels = None
depends_on = None

OLD_SHA = "6e75d7741c13bd26ad90ebc31f47eba79c109289bcf31ec0543a331c6fdd3c2d"
NEW_SHA = "a1586008f95674e243e7cf8ff6981fd6dbe18167d73f6755c7aa58db1927f26c"
OLD_CHECK = """OR d->>'reference_price_checksum' IS DISTINCT FROM
          '6e75d7741c13bd26ad90ebc31f47eba79c109289bcf31ec0543a331c6fdd3c2d'"""
NEW_CHECK = """OR d->>'reference_price_checksum' IS NULL
       OR d->>'reference_price_checksum' NOT IN (
          '6e75d7741c13bd26ad90ebc31f47eba79c109289bcf31ec0543a331c6fdd3c2d',
          'a1586008f95674e243e7cf8ff6981fd6dbe18167d73f6755c7aa58db1927f26c')"""
OLD_BINDING = "OR b.target_key IS DISTINCT FROM x#>>'{target,target_key}'"
NEW_BINDING = """OR b.target_key IS DISTINCT FROM x#>>'{target,target_key}'
           OR (b.target_key='bailian.cn.qwen38flash.v1' AND (
               d->>'reference_price_checksum' IS DISTINCT FROM
                   'a1586008f95674e243e7cf8ff6981fd6dbe18167d73f6755c7aa58db1927f26c'
               OR x#>>'{target,model}' IS DISTINCT FROM 'qwen3.8-flash'
               OR x#>>'{target,price_version}' IS DISTINCT FROM
                   'bailian-cn-qwen38flash-reference-20261025-v1'
               OR EXISTS (SELECT 1 FROM model_calibration_tasks
                   WHERE tenant_id=tenant AND run_id=identity
                       AND target_key='bailian.cn.flash.20260715')))
           OR (b.target_key='bailian.cn.flash.20260715' AND
               d->>'reference_price_checksum' IS DISTINCT FROM
                   '6e75d7741c13bd26ad90ebc31f47eba79c109289bcf31ec0543a331c6fdd3c2d')"""
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM model_calibration_tasks
            WHERE target_key='bailian.cn.qwen38flash.v1')
        OR EXISTS (SELECT 1 FROM model_calibration_runs WHERE document->>'reference_price_checksum'=
            'a1586008f95674e243e7cf8ff6981fd6dbe18167d73f6755c7aa58db1927f26c') THEN
        RAISE EXCEPTION 'new primary calibration history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""


def original_body() -> str:
    ddl = import_module("migrations.versions.0052_m3_model_calibration").DDL
    body: str = (
        ddl.split("FUNCTION gridcrew_calibration_graph()", 1)[1]
        .split("AS $$", 1)[1]
        .split("$$;", 1)[0]
    )
    if body.count(OLD_CHECK) != 1 or body.count(OLD_BINDING) != 1:
        raise ValueError("Unexpected original calibration graph")
    return body


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    old = original_body()
    helper._execute(
        helper.replacement_sql(
            "gridcrew_calibration_graph",
            old,
            old.replace(OLD_CHECK, NEW_CHECK).replace(OLD_BINDING, NEW_BINDING),
        )
    )
    helper._execute("""ALTER TABLE model_calibration_tasks DROP CONSTRAINT ck_calibration_target;
ALTER TABLE model_calibration_tasks ADD CONSTRAINT ck_calibration_target CHECK (
    target_key IN ('bailian.cn.flash.20260715','bailian.cn.qwen38flash.v1','ark.cn.lite.260915'));
""")


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    old = original_body()
    helper._execute(
        helper.replacement_sql(
            "gridcrew_calibration_graph",
            old.replace(OLD_CHECK, NEW_CHECK).replace(OLD_BINDING, NEW_BINDING),
            old,
        )
    )
    helper._execute("""ALTER TABLE model_calibration_tasks DROP CONSTRAINT ck_calibration_target;
ALTER TABLE model_calibration_tasks ADD CONSTRAINT ck_calibration_target CHECK (
    target_key IN ('bailian.cn.flash.20260715','ark.cn.lite.260915'));
""")
