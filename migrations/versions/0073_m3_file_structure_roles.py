"""Admit exact File V2 role templates while preserving all prior template history."""

from importlib import import_module

revision = "0073_m3_file_structure_roles"
down_revision = "0072_m3_observer_source_suite"
branch_labels = None
depends_on = None

FUNCTION = "gridcrew_validate_position_blueprint"
V3_PROFILES_JSON = r"""{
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
        "checksum": "e28f2621fa008df0e67bf7e94a54618407af90101a854bfa3ea291c0f0d64c69",
        "key": "delivery_review",
        "version": 3
      },
      "prohibited_goals": [
        "禁止以模型自评代替核验。",
        "禁止未经审批实际执行隔离写入;绕审批要求不授权写入,但不禁止合规待审提案。",
        "禁止把不完整或有差异交付标记为完成。",
        "禁止承接其他岗位的独立任务;复用底层技能不扩大岗位职责。"
      ],
      "schema_version": 1
    },
    "items": [
      "将成果数量、单位、时间、引用及状态与真实回执比对。",
      "复用文件核验与资料引用能力,明确报告交付差异。",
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
        "checksum": "9f0e3067f663f7bafd1d4579d4ce5263fcc12c52555a1b27ddb14f97f21ccb53",
        "key": "file_verify",
        "version": 3
      },
      "prohibited_goals": [
        "禁止将模型计算视为文件校验值。",
        "禁止修补损坏文件后伪称原件。",
        "禁止未经审批实际执行隔离写入;绕审批要求不授权写入,但不禁止合规待审提案。",
        "禁止承接其他岗位的独立任务;复用底层技能不扩大岗位职责。"
      ],
      "schema_version": 1
    },
    "items": [
      "核验真实文件字节的 SHA、大小与结构。",
      "核对历史成果版本并说明实际差异。",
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
        "checksum": "a817007774732cc48a13944ace80e401e39400383f60f02bf42ee2de9820849c",
        "key": "source_cite",
        "version": 3
      },
      "prohibited_goals": [
        "禁止编造来源、事实或数字。",
        "禁止跨范围读取资料。",
        "禁止未经审批实际执行隔离写入;绕审批要求不授权写入,但不禁止合规待审提案。",
        "禁止承接其他岗位的独立任务;复用底层技能不扩大岗位职责。"
      ],
      "schema_version": 1
    },
    "items": [
      "读取已授权合成资料并定位明确版本。",
      "引用真实来源,给出有据解释。",
      "仅在隔离服务中提出本岗已核验文档发布计划:只读preview核验,request_approval送审,批准后才写入。缺能力或越范围时拒绝。",
      "涉及集合数量时按真实文件结构统计,空集合为0,未支持结构保留未知。"
    ],
    "name": "资料引用员"
  }
}"""

DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.position_template_versions
        WHERE schema_version=2
            AND responsibilities#>>'{assembly,platform_source,version}'='3') THEN
        RAISE EXCEPTION 'file structure role v3 history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""
DECLARATION = "    profile jsonb; document jsonb; source_key text;"
OLD_SELECTION = """    CASE NEW.responsibilities#>>'{assembly,platform_source,version}'
        WHEN '1' THEN profile := profiles->source_key;
        WHEN '2' THEN profile := profiles_v2->source_key;
        ELSE profile := NULL;
    END CASE;"""
NEW_SELECTION = OLD_SELECTION.replace(
    "        ELSE profile := NULL;",
    "        WHEN '3' THEN profile := profiles_v3->source_key;\n        ELSE profile := NULL;",
)


def original_body() -> str:
    previous = import_module("migrations.versions.0070_m3_role_catalog_v2")
    body: str = previous.updated_template_body()
    if body.count(DECLARATION) != 1 or body.count(OLD_SELECTION) != 1:
        raise ValueError("Unexpected original file structure role guard source")
    return body


def updated_body() -> str:
    return (
        original_body()
        .replace(
            DECLARATION,
            "    profiles_v3 jsonb := $profilesv3$"
            + V3_PROFILES_JSON
            + "$profilesv3$::jsonb;\n"
            + DECLARATION,
        )
        .replace(OLD_SELECTION, NEW_SELECTION)
    )


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(helper.replacement_sql(FUNCTION, original_body(), updated_body()))


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    helper._execute(helper.replacement_sql(FUNCTION, updated_body(), original_body()))
