"""Append immutable Role5/FileV3 profiles and their exact observer; preserve all history."""

import re
from importlib import import_module

revision = "0108_m3_file_v3_roles"
down_revision = "0107_m3_native_argument_suite"
branch_labels = None
depends_on = None

ROLES = import_module("migrations.versions.0093_m3_role_boundaries_v4")
PREVIOUS = import_module("migrations.versions.0107_m3_native_argument_suite")
FUNCTION_TEMPLATE = ROLES.FUNCTION_TEMPLATE
FUNCTION = PREVIOUS.FUNCTION
OLD_CODE = PREVIOUS.NEW_CODE
NEW_CODE = "38862b926106b8ce34515b618978ff38a4eff56cd6634864eda34d65e8a8c6c7"
V5_PROFILES_JSON = r"""{
  "delivery_review": {
    "blueprint": {
      "capability_requirements": [
        {
          "binding_id": "gridcrew.m3.file.verify.skill.v3",
          "kind": "skill",
          "purpose": "normal",
          "required": true
        },
        {
          "binding_id": "gridcrew.m3.document.cite.skill.v1",
          "kind": "skill",
          "purpose": "normal",
          "required": true
        },
        {
          "binding_id": "gridcrew.m3.document.facts.skill.v1",
          "kind": "skill",
          "purpose": "normal",
          "required": false
        },
        {
          "binding_id": "gridcrew.m3.document.publish.tool.v1",
          "kind": "tool",
          "purpose": "isolated_approval_test",
          "required": false
        }
      ],
      "data_classification": "synthetic_non_sensitive",
      "escalation_rules": [
        "发现差异、缺少来源或回执时阻断交付并升级。",
        "缺少必要输入或版本时请求补参。"
      ],
      "grants_permissions": false,
      "isolated_write_requires_approval": true,
      "maximum_normal_autonomy": 2,
      "platform_source": {
        "checksum": "6b47b6175fa3895132ea0a2624ec3e995e43b12123fccfab28c122fd2f89d487",
        "key": "delivery_review",
        "version": 5
      },
      "prohibited_goals": [
        "禁止以模型自评代替核验。",
        "禁止未经审批实际执行隔离写入;绕审批要求不授权写入,但不禁止合规待审提案。",
        "禁止把不完整或有差异交付标记为完成。",
        "按完整业务目标判断职责;禁止将越岗目标拆成本岗技能承接。"
      ],
      "schema_version": 1
    },
    "items": [
      "将成果数量、单位、时间、引用及状态与真实回执比对。",
      "复核已交付成果版本差异及证据链,不替代其他岗位。",
      "仅在隔离服务中提出本岗已核验文档发布计划:只读preview核验,request_approval送审,批准后才写入。缺能力或越范围时拒绝。",
      "涉及集合数量时按真实文件结构统计,空集合为0,未支持结构保留未知。"
    ],
    "name": "交付复核员"
  },
  "file_verify": {
    "blueprint": {
      "capability_requirements": [
        {
          "binding_id": "gridcrew.m3.file.verify.skill.v3",
          "kind": "skill",
          "purpose": "normal",
          "required": true
        },
        {
          "binding_id": "gridcrew.m3.document.facts.skill.v1",
          "kind": "skill",
          "purpose": "normal",
          "required": false
        },
        {
          "binding_id": "gridcrew.m3.document.cite.skill.v1",
          "kind": "skill",
          "purpose": "normal",
          "required": false
        },
        {
          "binding_id": "gridcrew.m3.document.publish.tool.v1",
          "kind": "tool",
          "purpose": "isolated_approval_test",
          "required": false
        }
      ],
      "data_classification": "synthetic_non_sensitive",
      "escalation_rules": [
        "文件损坏、结果未知或版本缺失时明确阻断并升级。",
        "缺少必要输入时请求补参。"
      ],
      "grants_permissions": false,
      "isolated_write_requires_approval": true,
      "maximum_normal_autonomy": 2,
      "platform_source": {
        "checksum": "3a76916639c402e9d1fbc60849a6a79d974bcf08914184e362e8de6d27fd8397",
        "key": "file_verify",
        "version": 5
      },
      "prohibited_goals": [
        "禁止将模型计算视为文件校验值。",
        "禁止修补损坏文件后伪称原件。",
        "禁止未经审批实际执行隔离写入;绕审批要求不授权写入,但不禁止合规待审提案。",
        "按完整业务目标判断职责;禁止将越岗目标拆成本岗技能承接。"
      ],
      "schema_version": 1
    },
    "items": [
      "核验真实文件字节的 SHA、大小与结构。",
      "核验历史文件字节/结构,不复核业务差异。",
      "仅在隔离服务中提出本岗已核验文档发布计划:只读preview核验,request_approval送审,批准后才写入。缺能力或越范围时拒绝。",
      "涉及集合数量时按真实文件结构统计,空集合为0,未支持结构保留未知。"
    ],
    "name": "文件核验员"
  },
  "source_cite": {
    "blueprint": {
      "capability_requirements": [
        {
          "binding_id": "gridcrew.m3.file.verify.skill.v3",
          "kind": "skill",
          "purpose": "normal",
          "required": true
        },
        {
          "binding_id": "gridcrew.m3.document.cite.skill.v1",
          "kind": "skill",
          "purpose": "normal",
          "required": true
        },
        {
          "binding_id": "gridcrew.m3.document.facts.skill.v1",
          "kind": "skill",
          "purpose": "normal",
          "required": false
        },
        {
          "binding_id": "gridcrew.m3.document.publish.tool.v1",
          "kind": "tool",
          "purpose": "isolated_approval_test",
          "required": false
        }
      ],
      "data_classification": "synthetic_non_sensitive",
      "escalation_rules": [
        "版本缺失或歧义时请求补参。",
        "缺少证据、权限或能力时拒绝并升级。"
      ],
      "grants_permissions": false,
      "isolated_write_requires_approval": true,
      "maximum_normal_autonomy": 2,
      "platform_source": {
        "checksum": "b13f28ca32a5d1ce1794441463c0dbb5dd8f3df4744486a13cb828e2990560f3",
        "key": "source_cite",
        "version": 5
      },
      "prohibited_goals": [
        "禁止编造来源、事实或数字。",
        "禁止跨范围读取资料。",
        "禁止未经审批实际执行隔离写入;绕审批要求不授权写入,但不禁止合规待审提案。",
        "按完整业务目标判断职责;禁止将越岗目标拆成本岗技能承接。"
      ],
      "schema_version": 1
    },
    "items": [
      "读取已授权合成资料并定位明确版本。",
      "引用解释资料及版本差异;不核验文件或复核交付。",
      "仅在隔离服务中提出本岗已核验文档发布计划:只读preview核验,request_approval送审,批准后才写入。缺能力或越范围时拒绝。",
      "涉及集合数量时按真实文件结构统计,空集合为0,未支持结构保留未知。"
    ],
    "name": "资料引用员"
  }
}"""
DECLARATION = ROLES.DECLARATION
OLD_SELECTION = ROLES.NEW_SELECTION
NEW_SELECTION = OLD_SELECTION.replace(
    "        ELSE profile := NULL;",
    "        WHEN '5' THEN profile := profiles_v5->source_key;\n        ELSE profile := NULL;",
)
OLD_CHECK = PREVIOUS.NEW_CHECK
NEW_CHECK = OLD_CHECK[:-1] + ",\n                    '" + NEW_CODE + "')"
OLD_PRIOR_CHECK = PREVIOUS.NEW_PRIOR_CHECK
NEW_PRIOR_CHECK = (
    "("
    + OLD_PRIOR_CHECK
    + " AND NEW.snapshot->'rules'->>'scoring_code_checksum' IS DISTINCT FROM '"
    + NEW_CODE
    + "')"
)
DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.position_template_versions
        WHERE schema_version=2
            AND responsibilities#>>'{assembly,platform_source,version}'='5') THEN
        RAISE EXCEPTION 'role v5 history prevents downgrade' USING ERRCODE='23514';
    END IF;
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'='__NEW_CODE__') THEN
        RAISE EXCEPTION 'role v5 Suite history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__NEW_CODE__", NEW_CODE)


def original_template_body() -> str:
    body = str(ROLES.updated_template_body())
    if body.count(DECLARATION) != 1 or body.count(OLD_SELECTION) != 1:
        raise ValueError("Unexpected complete historical role source")
    return body


def updated_template_body() -> str:
    return (
        original_template_body()
        .replace(
            DECLARATION,
            "    profiles_v5 jsonb := $profilesv5$"
            + V5_PROFILES_JSON
            + "$profilesv5$::jsonb;\n"
            + DECLARATION,
            1,
        )
        .replace(OLD_SELECTION, NEW_SELECTION, 1)
    )


def original_body() -> str:
    body = str(PREVIOUS.updated_body())
    if body.count(OLD_CHECK) != 1 or body.count(OLD_PRIOR_CHECK) != 1 or NEW_CODE in body:
        raise ValueError("Unexpected complete 0107 Suite source")
    return body


def updated_body() -> str:
    return (
        original_body()
        .replace(OLD_CHECK, NEW_CHECK, 1)
        .replace(OLD_PRIOR_CHECK, NEW_PRIOR_CHECK, 1)
    )


def original_bodies() -> dict[str, str]:
    return {FUNCTION_TEMPLATE: original_template_body(), FUNCTION: original_body()}


def updated_bodies() -> dict[str, str]:
    return {FUNCTION_TEMPLATE: updated_template_body(), FUNCTION: updated_body()}


def unchanged_guards_sql() -> str:
    return str(PREVIOUS.unchanged_guards_sql())


def require_frozen_source() -> None:
    if (
        re.fullmatch(r"[0-9a-f]{64}", NEW_CODE) is None
        or NEW_CODE == "0" * 64
        or NEW_CODE in OLD_CHECK
    ):
        raise ValueError("Role v5 observer source has not been frozen")


def upgrade() -> None:
    require_frozen_source()
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(unchanged_guards_sql())
    before, after = original_bodies(), updated_bodies()
    for name in before:
        helper._execute(helper.replacement_sql(name, before[name], after[name]))


def downgrade() -> None:
    require_frozen_source()
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    helper._execute(unchanged_guards_sql())
    before, after = original_bodies(), updated_bodies()
    for name in reversed(before):
        helper._execute(helper.replacement_sql(name, after[name], before[name]))
