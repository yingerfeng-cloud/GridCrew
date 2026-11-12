"""Admit delivery V5 without changing Task, source, permission or result graph fences."""

from importlib import import_module

revision = "0111_m3_delivery_review"
down_revision = "0110_m3_file_composition"
branch_labels = None
depends_on = None

BASE = import_module("migrations.versions.0088_m3_file_v3_result_graph")
FUNCTION = BASE.DELIVERY
TEMPLATES = import_module("migrations.versions.0108_m3_file_v3_roles")
FUNCTION_TEMPLATE = TEMPLATES.FUNCTION_TEMPLATE
V6_PROFILES_JSON = r"""{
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
        },
        {
          "binding_id": "gridcrew.m3.delivery.review.skill.v1",
          "kind": "skill",
          "purpose": "normal",
          "required": true
        },
        {
          "binding_id": "gridcrew.m3.document.read.tool.v1",
          "kind": "tool",
          "purpose": "normal",
          "required": true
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
        "checksum": "86313a6c48e70f188afded3a4f78986bf869b3df144e9371aa4d78ef4aa8f2d3",
        "key": "delivery_review",
        "version": 6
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
      "涉及集合数量时按真实文件结构统计,空集合为0,未支持结构保留未知。",
      "通过本版明确装配的能力完成本岗目标,不将共享读取能力视为额外岗位授权。",
      "根据真实读取结果逐项比对数量、单位和时间,验证声明格式的来源引用,未知不作为通过。"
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
        "checksum": "d4879d60d8d883a0e62c663384aa7ce56b8ed5d921c47fc11cb6c1b790d106e9",
        "key": "file_verify",
        "version": 6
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
      "涉及集合数量时按真实文件结构统计,空集合为0,未支持结构保留未知。",
      "通过本版明确装配的能力完成本岗目标,不将共享读取能力视为额外岗位授权。"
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
        "checksum": "56e0214c92b74e116fe76410473aa687c411c5cac35a278595354a30b21c4771",
        "key": "source_cite",
        "version": 6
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
      "涉及集合数量时按真实文件结构统计,空集合为0,未支持结构保留未知。",
      "通过本版明确装配的能力完成本岗目标,不将共享读取能力视为额外岗位授权。"
    ],
    "name": "资料引用员"
  }
}"""
DECLARATION = TEMPLATES.DECLARATION
OLD_SELECTION = TEMPLATES.NEW_SELECTION
NEW_SELECTION = OLD_SELECTION.replace(
    "        ELSE profile := NULL;",
    "        WHEN '6' THEN profile := profiles_v6->source_key;\n        ELSE profile := NULL;",
)
OLD_PROFILE = "'gridcrew.task.agent.delivery.v4')"
NEW_PROFILE = "'gridcrew.task.agent.delivery.v4','gridcrew.task.agent.delivery.v5')"


def original_body() -> str:
    body = str(BASE.updated_bodies()[FUNCTION])
    if body.count(OLD_PROFILE) != 1 or "gridcrew.task.agent.delivery.v5" in body:
        raise ValueError("Unexpected complete current delivery graph source")
    return body


def updated_body() -> str:
    return original_body().replace(OLD_PROFILE, NEW_PROFILE, 1)


def original_template_body() -> str:
    body = str(TEMPLATES.updated_template_body())
    if body.count(DECLARATION) != 1 or body.count(OLD_SELECTION) != 1:
        raise ValueError("Unexpected complete current platform template source")
    return body


def updated_template_body() -> str:
    return (
        original_template_body()
        .replace(
            DECLARATION,
            "    profiles_v6 jsonb := $profilesv6$"
            + V6_PROFILES_JSON
            + "$profilesv6$::jsonb;\n"
            + DECLARATION,
            1,
        )
        .replace(OLD_SELECTION, NEW_SELECTION, 1)
    )


def original_bodies() -> dict[str, str]:
    return {FUNCTION_TEMPLATE: original_template_body(), FUNCTION: original_body()}


def updated_bodies() -> dict[str, str]:
    return {FUNCTION_TEMPLATE: updated_template_body(), FUNCTION: updated_body()}


DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.position_template_versions
        WHERE schema_version=2 AND responsibilities#>>'{assembly,platform_source,version}'='6') THEN
        RAISE EXCEPTION 'Role V6 history prevents downgrade' USING ERRCODE='23514';
    END IF;
    IF EXISTS (SELECT 1 FROM public.activity_operations
        WHERE operation_type='agent_delivery' AND
          external_receipt->'content_summary'->>'profile'='gridcrew.task.agent.delivery.v5') THEN
        RAISE EXCEPTION 'Delivery V5 history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    before, after = original_bodies(), updated_bodies()
    for name in before:
        helper._execute(helper.replacement_sql(name, before[name], after[name]))


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    before, after = original_bodies(), updated_bodies()
    for name in reversed(before):
        helper._execute(helper.replacement_sql(name, after[name], before[name]))
