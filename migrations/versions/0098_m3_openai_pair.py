"""Admit the authorized all-OpenAI target pair, preserving previous model history."""

from importlib import import_module

revision = "0098_m3_openai_pair"
down_revision = "0097_m3_approval_prompt_suite"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0086_m3_openai_provider")
PAIR_SHA = "ac89efc9a32af79a075556cf56c34608a0706396636853706ba463cf7d7c1063"
OLD_CHECK = PREVIOUS.NEW_CHECK
NEW_CHECK = OLD_CHECK[:-1] + ",\n          '" + PAIR_SHA + "')"
OLD_BINDING = PREVIOUS.NEW_BINDING
OLD_TERRA_REFERENCE = (
    "d->>'reference_price_checksum' IS DISTINCT FROM '" + PREVIOUS.OPENAI_SHA + "'"
)
NEW_BINDING = OLD_BINDING.replace(
    OLD_TERRA_REFERENCE,
    "d->>'reference_price_checksum' NOT IN ('" + PREVIOUS.OPENAI_SHA + "','" + PAIR_SHA + "')",
    1,
)
OPENAI_KEYS = "'openai.global.luna6.v1','openai.global.sol61.v1','openai.global.terra61.v1'"


def pair_binding() -> str:
    result = ""
    for key, model, thinking, price in (
        ("openai.global.luna6.v1", "gpt-6-luna", "none", "openai-luna6-usd-budget-20261106-v1"),
        ("openai.global.sol61.v1", "gpt-6.1-sol", "low", "openai-sol61-usd-budget-20261106-v1"),
    ):
        result += f"""
           OR (b.target_key='{key}' AND (
               d->>'reference_price_checksum' IS DISTINCT FROM '{PAIR_SHA}'
               OR x#>>'{{target,provider_profile}}' IS DISTINCT FROM 'openai_global_chat_v1'
               OR x#>>'{{target,model}}' IS DISTINCT FROM '{model}'
               OR x#>>'{{target,base_url}}' IS DISTINCT FROM 'https://api.openai.com/v1'
               OR x#>>'{{target,credential_ref}}' IS DISTINCT FROM 'env:OPENAI_API_KEY'
               OR x#>>'{{target,region}}' IS DISTINCT FROM 'global'
               OR x#>>'{{target,thinking}}' IS DISTINCT FROM '{thinking}'
               OR x#>>'{{target,price_version}}' IS DISTINCT FROM '{price}'
               OR EXISTS (SELECT 1 FROM model_calibration_tasks
                   WHERE tenant_id=tenant AND run_id=identity
                   AND target_key NOT IN ({OPENAI_KEYS}))))
"""  # noqa: S608 -- fixed migration literals; no caller values.
    result += f"""
           OR (d->>'reference_price_checksum'='{PAIR_SHA}'
               AND (b.target_key NOT IN ({OPENAI_KEYS})
                   OR NOT EXISTS (SELECT 1 FROM model_calibration_tasks
                       WHERE tenant_id=tenant AND run_id=identity
                       AND target_key IN ('openai.global.luna6.v1','openai.global.sol61.v1'))))
"""  # noqa: S608 -- fixed migration target literals and checksum only.
    return result


def original_body() -> str:
    body = str(PREVIOUS.updated_body())
    if (
        body.count(OLD_CHECK) != 1
        or body.count(OLD_BINDING) != 1
        or OLD_BINDING.count(OLD_TERRA_REFERENCE) != 1
    ):
        raise ValueError("Unexpected previous calibration graph")
    return body


def updated_body() -> str:
    return (
        original_body()
        .replace(OLD_CHECK, NEW_CHECK, 1)
        .replace(OLD_BINDING, NEW_BINDING + pair_binding(), 1)
    )


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(
        helper.replacement_sql("gridcrew_calibration_graph", original_body(), updated_body())
    )
    helper._execute("""ALTER TABLE model_calibration_tasks DROP CONSTRAINT ck_calibration_target;
ALTER TABLE model_calibration_tasks ADD CONSTRAINT ck_calibration_target CHECK (
    target_key IN ('bailian.cn.flash.20260715','bailian.cn.qwen38flash.v1',
        'ark.cn.lite.260915','openai.global.terra61.v1',
        'openai.global.luna6.v1','openai.global.sol61.v1'));
""")


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(f"""DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM model_calibration_tasks
        WHERE target_key IN ('openai.global.luna6.v1','openai.global.sol61.v1'))
        OR EXISTS (SELECT 1 FROM model_calibration_runs
            WHERE document->>'reference_price_checksum'='{PAIR_SHA}') THEN
        RAISE EXCEPTION 'OpenAI pair history prevents destructive downgrade' USING ERRCODE='23514';
    END IF;
END $$;
""")  # noqa: S608 -- the only interpolation is the frozen reference checksum.
    helper._execute(
        helper.replacement_sql("gridcrew_calibration_graph", updated_body(), original_body())
    )
    helper._execute("""ALTER TABLE model_calibration_tasks DROP CONSTRAINT ck_calibration_target;
ALTER TABLE model_calibration_tasks ADD CONSTRAINT ck_calibration_target CHECK (
    target_key IN ('bailian.cn.flash.20260715','bailian.cn.qwen38flash.v1',
        'ark.cn.lite.260915','openai.global.terra61.v1'));
""")
