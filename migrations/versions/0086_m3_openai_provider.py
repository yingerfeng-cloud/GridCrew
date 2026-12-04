"""Add the exact OpenAI calibration identity without changing any saved Task or source."""

from importlib import import_module

revision = "0086_m3_openai_provider"
down_revision = "0085_m3_sandbox_task"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0064_m3_qwen38_primary")
OPENAI_SHA = "e05fc690e7c3ab028871086d839b5b84e22161cc3c4d6ac410587c8209b468a6"
OLD_CHECK = PREVIOUS.NEW_CHECK
NEW_CHECK = OLD_CHECK[:-1] + ",\n          '" + OPENAI_SHA + "')"
OLD_BINDING = PREVIOUS.NEW_BINDING
NEW_BINDING = (
    OLD_BINDING
    + """
           OR (b.target_key='openai.global.terra61.v1' AND (
               d->>'reference_price_checksum' IS DISTINCT FROM '__OPENAI_SHA__'
               OR x#>>'{target,provider_profile}' IS DISTINCT FROM 'openai_global_chat_v1'
               OR x#>>'{target,model}' IS DISTINCT FROM 'gpt-6.1-terra'
               OR x#>>'{target,base_url}' IS DISTINCT FROM 'https://api.openai.com/v1'
               OR x#>>'{target,credential_ref}' IS DISTINCT FROM 'env:OPENAI_API_KEY'
               OR x#>>'{target,region}' IS DISTINCT FROM 'global'
               OR x#>>'{target,thinking}' IS DISTINCT FROM 'low'
               OR x#>>'{target,price_version}' IS DISTINCT FROM
                   'openai-terra61-usd-budget-20261029-v1'
               OR EXISTS (SELECT 1 FROM model_calibration_tasks
                   WHERE tenant_id=tenant AND run_id=identity AND target_key LIKE 'bailian.%')))
""".replace("__OPENAI_SHA__", OPENAI_SHA)
)
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM model_calibration_tasks
            WHERE target_key='openai.global.terra61.v1')
        OR EXISTS (SELECT 1 FROM model_calibration_runs
            WHERE document->>'reference_price_checksum'='__OPENAI_SHA__') THEN
        RAISE EXCEPTION 'OpenAI calibration history prevents destructive downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__OPENAI_SHA__", OPENAI_SHA)


def original_body() -> str:
    body: str = (
        PREVIOUS.original_body()
        .replace(PREVIOUS.OLD_CHECK, PREVIOUS.NEW_CHECK)
        .replace(PREVIOUS.OLD_BINDING, PREVIOUS.NEW_BINDING)
    )
    if body.count(OLD_CHECK) != 1 or body.count(OLD_BINDING) != 1:
        raise ValueError("Unexpected previous calibration graph")
    return body


def updated_body() -> str:
    return original_body().replace(OLD_CHECK, NEW_CHECK).replace(OLD_BINDING, NEW_BINDING)


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(
        helper.replacement_sql("gridcrew_calibration_graph", original_body(), updated_body())
    )
    helper._execute("""ALTER TABLE model_calibration_tasks DROP CONSTRAINT ck_calibration_target;
ALTER TABLE model_calibration_tasks ADD CONSTRAINT ck_calibration_target CHECK (
    target_key IN ('bailian.cn.flash.20260715','bailian.cn.qwen38flash.v1',
                  'ark.cn.lite.260915','openai.global.terra61.v1'));
""")


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    helper._execute(
        helper.replacement_sql("gridcrew_calibration_graph", updated_body(), original_body())
    )
    helper._execute("""ALTER TABLE model_calibration_tasks DROP CONSTRAINT ck_calibration_target;
ALTER TABLE model_calibration_tasks ADD CONSTRAINT ck_calibration_target CHECK (
    target_key IN ('bailian.cn.flash.20260715','bailian.cn.qwen38flash.v1','ark.cn.lite.260915'));
""")
