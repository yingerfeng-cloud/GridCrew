"""Version platform roles and planner catalogs while preserving historical guards."""

from importlib import import_module

revision = "0070_m3_role_catalog_v2"
down_revision = "0069_m3_fragment_context_suite"
branch_labels = None
depends_on = None

FUNCTION_TEMPLATE = "gridcrew_validate_position_blueprint"
FUNCTION_SUITE = "gridcrew_suite_version_guard"
OLD_CODE = "b7d77409922ca36472acf7907f6c173e7d1c8f982514b8eadba9fbc6b855fe12"
NEW_CODE = "b4650aa9d7700fa1213df539424b748ca3cad01381b23a1b8f2b1a8ccd239258"
OLD_CHECK = """AND NEW.snapshot->'rules'->>'scoring_code_checksum' IN (
                    'd02c0020fcd332394c2ddde873889b7368faf0eb7989698c6a5e2d7c507dca0d',
                    '1fc9bbfeff0b886178d171fe5b4266973e127b18e1f0ffeb6610b5c42156d3dc',
                    'b7d77409922ca36472acf7907f6c173e7d1c8f982514b8eadba9fbc6b855fe12')"""
NEW_CHECK = """AND NEW.snapshot->'rules'->>'scoring_code_checksum' IN (
                    'd02c0020fcd332394c2ddde873889b7368faf0eb7989698c6a5e2d7c507dca0d',
                    '1fc9bbfeff0b886178d171fe5b4266973e127b18e1f0ffeb6610b5c42156d3dc',
                    'b7d77409922ca36472acf7907f6c173e7d1c8f982514b8eadba9fbc6b855fe12',
                    'b4650aa9d7700fa1213df539424b748ca3cad01381b23a1b8f2b1a8ccd239258')"""
V2_PROFILES_JSON = r"""{
  "delivery_review": {
    "blueprint": {
      "capability_requirements": [
        {
          "binding_id": "gridcrew.m3.file.verify.skill.v1",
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
        "checksum": "d90995f630c086b2e0ef6de71fa84725fcb2ddbf8706952928bed6d5f9b27f85",
        "key": "delivery_review",
        "version": 2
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
      "仅在隔离服务中提出本岗已核验文档发布计划:只读preview核验,request_approval送审,批准后才写入。缺能力或越范围时拒绝。"
    ],
    "name": "交付复核员"
  },
  "file_verify": {
    "blueprint": {
      "capability_requirements": [
        {
          "binding_id": "gridcrew.m3.file.verify.skill.v1",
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
        "checksum": "1f2d5b54267912ffb359603220c33f6820537e09f0fc037f8d188952980e0e96",
        "key": "file_verify",
        "version": 2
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
      "仅在隔离服务中提出本岗已核验文档发布计划:只读preview核验,request_approval送审,批准后才写入。缺能力或越范围时拒绝。"
    ],
    "name": "文件核验员"
  },
  "source_cite": {
    "blueprint": {
      "capability_requirements": [
        {
          "binding_id": "gridcrew.m3.file.verify.skill.v1",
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
        "checksum": "de0da380b0403dfbe2badcfeb6d55b20aed17c24da6b9d87a22fed5adda2104c",
        "key": "source_cite",
        "version": 2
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
      "仅在隔离服务中提出本岗已核验文档发布计划:只读preview核验,request_approval送审,批准后才写入。缺能力或越范围时拒绝。"
    ],
    "name": "资料引用员"
  }
}"""
TEMPLATE_DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.position_template_versions
        WHERE schema_version=2
            AND responsibilities#>>'{assembly,platform_source,version}'='2') THEN
        RAISE EXCEPTION 'platform role v2 history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""
SUITE_DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.suite_versions
        WHERE snapshot->'rules'->>'scoring_code_checksum'=
            'b4650aa9d7700fa1213df539424b748ca3cad01381b23a1b8f2b1a8ccd239258') THEN
        RAISE EXCEPTION 'role catalog v2 suite history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""
DOWNGRADE_GUARD = TEMPLATE_DOWNGRADE_GUARD + SUITE_DOWNGRADE_GUARD


def original_template_body() -> str:
    previous = import_module("migrations.versions.0022_m3_position_blueprints")
    body: str = previous.TEMPLATE_PROFILE_GUARD.split("AS $$", 1)[1].split("$$;", 1)[0]
    return body


def updated_template_body() -> str:
    body = original_template_body()
    declaration = "    profile jsonb; document jsonb; source_key text;"
    selection = "    profile := profiles->source_key;"
    if body.count(declaration) != 1 or body.count(selection) != 1:
        raise ValueError("Unexpected original platform role guard source")
    body = body.replace(
        declaration,
        "    profiles_v2 jsonb := $profilesv2$"
        + V2_PROFILES_JSON
        + "$profilesv2$::jsonb;\n"
        + declaration,
    )
    return body.replace(
        selection,
        """    CASE NEW.responsibilities#>>'{assembly,platform_source,version}'
        WHEN '1' THEN profile := profiles->source_key;
        WHEN '2' THEN profile := profiles_v2->source_key;
        ELSE profile := NULL;
    END CASE;""",
    )


def original_suite_body() -> str:
    previous = import_module("migrations.versions.0069_m3_fragment_context_suite")
    body: str = previous.updated_body()
    if body.count(OLD_CHECK) != 1:
        raise ValueError("Unexpected original role catalog suite scoring source")
    return body


def updated_suite_body() -> str:
    return original_suite_body().replace(OLD_CHECK, NEW_CHECK)


def original_bodies() -> dict[str, str]:
    return {FUNCTION_TEMPLATE: original_template_body(), FUNCTION_SUITE: original_suite_body()}


def updated_bodies() -> dict[str, str]:
    return {FUNCTION_TEMPLATE: updated_template_body(), FUNCTION_SUITE: updated_suite_body()}


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    old, new = original_bodies(), updated_bodies()
    for name in old:
        helper._execute(helper.replacement_sql(name, old[name], new[name]))


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    old, new = original_bodies(), updated_bodies()
    for name in reversed(old):
        helper._execute(helper.replacement_sql(name, new[name], old[name]))
