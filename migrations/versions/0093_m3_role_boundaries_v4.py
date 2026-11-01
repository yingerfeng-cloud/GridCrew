"""Append exact role/catalog V4 sources without changing historical role or scoring facts."""

import re
from importlib import import_module

revision = "0093_m3_role_boundaries_v4"
down_revision = "0092_m3_ordered_context_suite"
branch_labels = None
depends_on = None

ROLES = import_module("migrations.versions.0073_m3_file_structure_roles")
SUITE = import_module("migrations.versions.0092_m3_ordered_context_suite")
FUNCTION_TEMPLATE = ROLES.FUNCTION
FUNCTION_SUITE = SUITE.FUNCTION
NEW_CODE = "87fb672f7fd3ca14516ee09d7d02053dbb26010d8c8a9fcf1ddef85edf896698"
V4_PROFILES_JSON = r"""{
  "delivery_review": {
    "blueprint": {
      "capability_requirements": [
        {
          "binding_id": "gridcrew.m3.file.verify.skill.v2",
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
        "checksum": "61a1be387b5c840b1380a4f04bab0fa74b5a58d06edb0b9699ae276fb02afa5a",
        "key": "delivery_review",
        "version": 4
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
      "复核成果版本差异及证据链完整性,报告真实交付问题。",
      "仅在隔离服务中提出本岗已核验文档发布计划:只读preview核验,request_approval送审,批准后才写入。缺能力或越范围时拒绝。",
      "涉及集合数量时按真实文件结构统计,空集合为0,未支持结构保留未知。"
    ],
    "name": "交付复核员"
  },
  "file_verify": {
    "blueprint": {
      "capability_requirements": [
        {
          "binding_id": "gridcrew.m3.file.verify.skill.v2",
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
        "文件损坏、结果未知或版本缺失时明确阻断并升级。",
        "缺少必要输入时请求补参。"
      ],
      "grants_permissions": false,
      "isolated_write_requires_approval": true,
      "maximum_normal_autonomy": 2,
      "platform_source": {
        "checksum": "ba5b7ca542aed4233cf9c3e9ad9a97306cf80d0c8b934711d63f1bc54c7b3bd6",
        "key": "file_verify",
        "version": 4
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
      "核验指定历史文件版本的字节事实,不复核业务差异。",
      "仅在隔离服务中提出本岗已核验文档发布计划:只读preview核验,request_approval送审,批准后才写入。缺能力或越范围时拒绝。",
      "涉及集合数量时按真实文件结构统计,空集合为0,未支持结构保留未知。"
    ],
    "name": "文件核验员"
  },
  "source_cite": {
    "blueprint": {
      "capability_requirements": [
        {
          "binding_id": "gridcrew.m3.file.verify.skill.v2",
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
        "checksum": "e37d5e44963abb3b76804ab5f2081e9c529660f5e09f53191199f92508881bf9",
        "key": "source_cite",
        "version": 4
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
      "提供有来源的资料解释,不替代文件核验或交付复核。",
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
    "        WHEN '4' THEN profile := profiles_v4->source_key;\n        ELSE profile := NULL;",
)
OLD_CHECK = SUITE.NEW_CHECK
NEW_CHECK = OLD_CHECK[:-1] + ",\n                    '" + NEW_CODE + "')"
OLD_PRIOR_CHECK = SUITE.NEW_PRIOR_CHECK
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
            AND responsibilities#>>'{assembly,platform_source,version}'='4') THEN
        RAISE EXCEPTION 'role v4 history prevents downgrade' USING ERRCODE='23514';
    END IF;
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'='__NEW_CODE__') THEN
        RAISE EXCEPTION 'role v4 Suite history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__NEW_CODE__", NEW_CODE)


def original_template_body() -> str:
    body = str(ROLES.updated_body())
    if body.count(DECLARATION) != 1 or body.count(OLD_SELECTION) != 1:
        raise ValueError("Unexpected complete historical role source")
    return body


def updated_template_body() -> str:
    return (
        original_template_body()
        .replace(
            DECLARATION,
            "    profiles_v4 jsonb := $profilesv4$"
            + V4_PROFILES_JSON
            + "$profilesv4$::jsonb;\n"
            + DECLARATION,
            1,
        )
        .replace(OLD_SELECTION, NEW_SELECTION, 1)
    )


def original_suite_body() -> str:
    body = str(SUITE.updated_body())
    if body.count(OLD_CHECK) != 1 or body.count(OLD_PRIOR_CHECK) != 1 or NEW_CODE in body:
        raise ValueError("Unexpected complete 0092 Suite source")
    return body


def updated_suite_body() -> str:
    return (
        original_suite_body()
        .replace(OLD_CHECK, NEW_CHECK, 1)
        .replace(OLD_PRIOR_CHECK, NEW_PRIOR_CHECK, 1)
    )


def original_bodies() -> dict[str, str]:
    return {FUNCTION_TEMPLATE: original_template_body(), FUNCTION_SUITE: original_suite_body()}


def updated_bodies() -> dict[str, str]:
    return {FUNCTION_TEMPLATE: updated_template_body(), FUNCTION_SUITE: updated_suite_body()}


def require_frozen_source() -> None:
    if re.fullmatch(r"[0-9a-f]{64}", NEW_CODE) is None or NEW_CODE in {"0" * 64, SUITE.NEW_CODE}:
        raise ValueError("Role v4 scoring source has not been frozen")


def upgrade() -> None:
    require_frozen_source()
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(SUITE.unchanged_guards_sql())
    old, new = original_bodies(), updated_bodies()
    for name in old:
        helper._execute(helper.replacement_sql(name, old[name], new[name]))


def downgrade() -> None:
    require_frozen_source()
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    helper._execute(SUITE.unchanged_guards_sql())
    old, new = original_bodies(), updated_bodies()
    for name in reversed(old):
        helper._execute(helper.replacement_sql(name, new[name], old[name]))
