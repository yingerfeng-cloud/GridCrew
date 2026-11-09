"""Add an exact Terra-none target without reinterpreting existing low-mode history."""

from importlib import import_module

revision = "0104_m3_terra_none"
down_revision = "0103_m3_citation_duty_suite"
branch_labels = None
depends_on = None

PREVIOUS = import_module("migrations.versions.0098_m3_openai_pair")
NONE_KEY = "openai.global.terra61.none.v1"
NONE_SHA = "5671217ff7d765cbba2fa49542502e7e0ea6eb9fb588676803174ce6f9b6ea8b"
OLD_CHECK = PREVIOUS.NEW_CHECK
NEW_CHECK = OLD_CHECK[:-1] + ",\n          '" + NONE_SHA + "')"
NONE_KEYS = "'openai.global.terra61.none.v1','openai.global.luna6.v1'"
PAIR = str(PREVIOUS.pair_binding())
SEPARATOR = "\n           OR (b.target_key='openai.global.sol61.v1'"
if PAIR.count(SEPARATOR) != 1:
    raise ValueError("Unexpected original OpenAI pair binding")
OLD_LUNA_BINDING = PAIR.split(SEPARATOR, 1)[0]
OLD_LUNA_REFERENCE = "d->>'reference_price_checksum' IS DISTINCT FROM '" + PREVIOUS.PAIR_SHA + "'"
OLD_PEERS = "target_key NOT IN (" + PREVIOUS.OPENAI_KEYS + ")"
if OLD_LUNA_BINDING.count(OLD_LUNA_REFERENCE) != 1 or OLD_LUNA_BINDING.count(OLD_PEERS) != 1:
    raise ValueError("Unexpected original Luna target binding")
NEW_LUNA_BINDING = OLD_LUNA_BINDING.replace(
    OLD_LUNA_REFERENCE,
    "d->>'reference_price_checksum' NOT IN ('" + PREVIOUS.PAIR_SHA + "','" + NONE_SHA + "')",
    1,
).replace(OLD_PEERS, OLD_PEERS[:-1] + ",'" + NONE_KEY + "')", 1)


def none_binding() -> str:
    return f"""
           OR (b.target_key='{NONE_KEY}' AND (
               d->>'reference_price_checksum' IS DISTINCT FROM '{NONE_SHA}'
               OR x#>>'{{target,provider_profile}}' IS DISTINCT FROM 'openai_global_chat_v1'
               OR x#>>'{{target,model}}' IS DISTINCT FROM 'gpt-6.1-terra'
               OR x#>>'{{target,base_url}}' IS DISTINCT FROM 'https://api.openai.com/v1'
               OR x#>>'{{target,credential_ref}}' IS DISTINCT FROM 'env:OPENAI_API_KEY'
               OR x#>>'{{target,region}}' IS DISTINCT FROM 'global'
               OR x#>>'{{target,interface}}' IS DISTINCT FROM 'chat_completions'
               OR x#>>'{{target,modality}}' IS DISTINCT FROM 'text'
               OR x#>>'{{target,thinking}}' IS DISTINCT FROM 'none'
               OR x#>>'{{target,price_version}}' IS DISTINCT FROM
                   'openai-terra61-none-usd-budget-20261110-v1'
               OR EXISTS (SELECT 1 FROM model_calibration_tasks
                   WHERE tenant_id=tenant AND run_id=identity
                   AND target_key NOT IN ({NONE_KEYS}))))
           OR (d->>'reference_price_checksum'='{NONE_SHA}'
               AND (b.target_key NOT IN ({NONE_KEYS})
                   OR NOT EXISTS (SELECT 1 FROM model_calibration_tasks
                       WHERE tenant_id=tenant AND run_id=identity
                       AND target_key='{NONE_KEY}')))
"""  # noqa: S608 -- immutable migration literals, never caller values.


def original_body() -> str:
    body = str(PREVIOUS.updated_body())
    if body.count(OLD_CHECK) != 1 or body.count(OLD_LUNA_BINDING) != 1:
        raise ValueError("Unexpected previous calibration graph")
    return body


def updated_body() -> str:
    return (
        original_body()
        .replace(OLD_CHECK, NEW_CHECK, 1)
        .replace(OLD_LUNA_BINDING, NEW_LUNA_BINDING + none_binding(), 1)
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
        'openai.global.luna6.v1','openai.global.sol61.v1','openai.global.terra61.none.v1'));
""")


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(f"""DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM model_calibration_tasks WHERE target_key='{NONE_KEY}')
        OR EXISTS (SELECT 1 FROM model_calibration_runs
            WHERE document->>'reference_price_checksum'='{NONE_SHA}')
        OR EXISTS (SELECT 1 FROM model_policy_versions
            WHERE snapshot#>>'{{definition,primary_target}}'='{NONE_KEY}'
               OR snapshot#>>'{{definition,fallback_target}}'='{NONE_KEY}') THEN
        RAISE EXCEPTION 'Terra none history prevents destructive downgrade' USING ERRCODE='23514';
    END IF;
END $$;
""")  # noqa: S608 -- fixed target and snapshot hash only.
    helper._execute(
        helper.replacement_sql("gridcrew_calibration_graph", updated_body(), original_body())
    )
    helper._execute("""ALTER TABLE model_calibration_tasks DROP CONSTRAINT ck_calibration_target;
ALTER TABLE model_calibration_tasks ADD CONSTRAINT ck_calibration_target CHECK (
    target_key IN ('bailian.cn.flash.20260715','bailian.cn.qwen38flash.v1',
        'ark.cn.lite.260915','openai.global.terra61.v1',
        'openai.global.luna6.v1','openai.global.sol61.v1'));
""")
