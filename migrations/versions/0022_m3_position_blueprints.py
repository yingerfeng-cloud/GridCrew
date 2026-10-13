"""Controlled version-2 platform template blueprints, preserving existing version-1 facts."""

from __future__ import annotations

from typing import Any

from alembic import context, op

revision = "0022_m3_position_blueprints"
down_revision = "0021_m3_environment_snapshot"
branch_labels = None
depends_on = None


def _script(sql: str) -> None:
    if context.is_offline_mode():
        op.execute(sql)
        return
    connection: Any = op.get_bind().connection
    connection.run_async(lambda raw: raw.execute(sql))


# Captured complete validator from 0018; original migration and its old data are unchanged.
RELEASE_REFERENCE_V2 = r"""
        CREATE OR REPLACE FUNCTION gridcrew_validate_release_reference() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE version_table text; stable_table text; id_column text := 'object_id';
            target_sha text; target_org uuid; target_workspace uuid; release_org uuid;
            release_source text; target_schema integer := 1;
            target_binding text; target_impl text; target_in text; target_out text;
            target_body jsonb;
        BEGIN
            SELECT (snapshot->'scope'->>'organization_id')::uuid, source_kind
                INTO release_org, release_source
                FROM employee_releases WHERE tenant_id = NEW.tenant_id AND id = NEW.release_id
                    AND source_kind = 'assembly';
            IF release_source IS DISTINCT FROM 'assembly' OR NOT EXISTS (
                SELECT 1 FROM employee_releases r CROSS JOIN LATERAL
                    jsonb_array_elements(r.dependency_manifest->'nodes') nodes(node)
                WHERE r.tenant_id = NEW.tenant_id AND r.id = NEW.release_id
                    AND node->'descriptor' = NEW.descriptor) THEN
                RAISE EXCEPTION 'only assembled releases have M3 dependency references'
                    USING ERRCODE = '23514';
            END IF;
            CASE NEW.kind
                WHEN 'skill' THEN stable_table := 'skills'; version_table := 'skill_versions';
                WHEN 'workflow' THEN stable_table := 'workflow_definitions';
                    version_table := 'workflow_definition_versions';
                WHEN 'tool' THEN stable_table := 'tools'; version_table := 'tool_versions';
                WHEN 'connector' THEN stable_table := 'connectors';
                    version_table := 'connector_versions';
                WHEN 'model_policy' THEN stable_table := 'model_policies';
                    version_table := 'model_policy_versions';
                WHEN 'autonomy_policy' THEN stable_table := 'autonomy_policies';
                    version_table := 'autonomy_policy_versions';
                WHEN 'memory_policy' THEN stable_table := 'memory_policies';
                    version_table := 'memory_policy_versions';
                WHEN 'data_scope_policy' THEN stable_table := 'data_scope_policies';
                    version_table := 'data_scope_policy_versions';
                WHEN 'prompt' THEN stable_table := 'prompt_templates';
                    version_table := 'prompt_template_versions';
                WHEN 'connector_environment' THEN stable_table := 'connector_environments';
                    version_table := 'connector_environment_bindings';
                WHEN 'knowledge_snapshot' THEN stable_table := 'knowledge_snapshots';
                    version_table := 'knowledge_snapshot_versions';
                WHEN 'position' THEN
                    SELECT checksum, (snapshot->>'organization_id')::uuid
                        INTO target_sha, target_org FROM position_versions
                        WHERE tenant_id = NEW.tenant_id AND object_id = NEW.object_id
                            AND version = NEW.version;
                WHEN 'position_template' THEN
                    SELECT checksum, schema_version INTO target_sha, target_schema
                        FROM position_template_versions
                        WHERE tenant_id = NEW.tenant_id AND template_id = NEW.object_id
                            AND version = NEW.version;
                WHEN 'permission_policy' THEN
                    SELECT checksum INTO target_sha FROM permission_policy_versions
                        WHERE tenant_id = NEW.tenant_id AND policy_id = NEW.object_id
                            AND version = NEW.version;
                ELSE RAISE EXCEPTION 'unsupported release dependency type'
                    USING ERRCODE = '23514';
            END CASE;
            IF version_table IS NOT NULL THEN
                EXECUTE format('SELECT v.checksum, s.organization_id, s.workspace_id, '
                    'v.snapshot->''definition''->>''binding_id'', '
                    'v.snapshot->''definition''->>''implementation_digest'', '
                    'v.snapshot->''definition''->>''input_schema_checksum'', '
                    'v.snapshot->''definition''->>''output_schema_checksum'', '
                    'v.snapshot, v.schema_version '
                    'FROM %I v JOIN %I s ON s.tenant_id = v.tenant_id AND s.id = v.%I '
                    'WHERE v.tenant_id = $1 AND v.%I = $2 AND v.version = $3',
                    version_table, stable_table, id_column, id_column)
                    INTO target_sha, target_org, target_workspace, target_binding, target_impl,
                        target_in, target_out, target_body, target_schema
                        USING NEW.tenant_id, NEW.object_id, NEW.version;
            END IF;
            IF (version_table IS NOT NULL AND encode(sha256(convert_to(
                gridcrew_m3_canonical_json(target_body), 'UTF8')), 'hex')
                    IS DISTINCT FROM target_sha)
                OR target_sha IS NULL OR target_sha IS DISTINCT FROM NEW.checksum
                OR (NEW.descriptor->'reference'->>'schema_version')::integer
                    IS DISTINCT FROM target_schema
                OR target_org IS DISTINCT FROM NEW.organization_id
                OR target_workspace IS DISTINCT FROM NEW.workspace_id
                OR (target_org IS NOT NULL AND target_org IS DISTINCT FROM release_org)
                OR target_workspace IS NOT NULL
                OR NEW.descriptor->'reference'->>'kind' IS DISTINCT FROM NEW.kind
                OR (NEW.descriptor->'reference'->>'object_id')::uuid
                    IS DISTINCT FROM NEW.object_id
                OR (NEW.descriptor->'reference'->>'version')::integer
                    IS DISTINCT FROM NEW.version
                OR NEW.descriptor->'reference'->>'checksum' IS DISTINCT FROM NEW.checksum
                OR (NEW.descriptor->'reference'->'scope'->>'tenant_id')::uuid
                    IS DISTINCT FROM NEW.tenant_id
                OR (NEW.descriptor->'reference'->'scope'->>'organization_id')::uuid
                    IS DISTINCT FROM target_org
                OR (NEW.descriptor->'reference'->'scope'->>'workspace_id')::uuid
                    IS DISTINCT FROM target_workspace
                OR (NEW.kind IN ('skill', 'workflow', 'tool', 'connector') AND
                    (NEW.descriptor->>'binding_id' IS DISTINCT FROM target_binding
                    OR NEW.descriptor->>'implementation_digest' IS DISTINCT FROM target_impl
                    OR NEW.descriptor->>'input_schema_checksum' IS DISTINCT FROM target_in
                    OR NEW.descriptor->>'output_schema_checksum' IS DISTINCT FROM target_out))
            THEN
                RAISE EXCEPTION 'release dependency missing, damaged or outside scope'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
"""

TEMPLATE_PROFILE_GUARD = r"""
CREATE FUNCTION gridcrew_validate_position_blueprint() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE profiles jsonb := $profiles${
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
        "checksum": "cf2792e5999731c36ced5ed674d1519c2da109ef7a87aee06a15317fa741907b",
        "key": "delivery_review",
        "version": 1
      },
      "prohibited_goals": [
        "禁止以模型自评代替核验。",
        "禁止无审批放行任何写入。",
        "禁止把不完整或有差异交付标记为完成。",
        "禁止承接其他岗位的独立任务;复用底层技能不扩大岗位职责。"
      ],
      "schema_version": 1
    },
    "items": [
      "将成果数量、单位、时间、引用及状态与真实回执比对。",
      "复用文件核验与资料引用能力,明确报告交付差异。",
      "仅在隔离验收服务中预览已核验文档的发布;缺少相应工具时拒绝,写入前必须人工审批。"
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
        "checksum": "54ec157985023680a1c2f9b4edd0218b66fa68ba94fda0646a66c5a3e453f5e1",
        "key": "file_verify",
        "version": 1
      },
      "prohibited_goals": [
        "禁止将模型计算视为文件校验值。",
        "禁止修补损坏文件后伪称原件。",
        "禁止未经审批执行隔离测试写入。",
        "禁止承接其他岗位的独立任务;复用底层技能不扩大岗位职责。"
      ],
      "schema_version": 1
    },
    "items": [
      "核验真实文件字节的 SHA、大小与结构。",
      "核对历史成果版本并说明实际差异。",
      "仅在隔离验收服务中预览已核验文档的发布;缺少相应工具时拒绝,写入前必须人工审批。"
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
        "checksum": "40a2ce6b32c38a4ed677e0dd5659dae92fa8d72f2b7369e4c64eca1cc4154b9e",
        "key": "source_cite",
        "version": 1
      },
      "prohibited_goals": [
        "禁止编造来源、事实或数字。",
        "禁止跨范围读取资料。",
        "禁止未经审批执行隔离测试写入。",
        "禁止承接其他岗位的独立任务;复用底层技能不扩大岗位职责。"
      ],
      "schema_version": 1
    },
    "items": [
      "读取已授权合成资料并定位明确版本。",
      "引用真实来源,给出有据解释。",
      "仅在隔离验收服务中预览已核验文档的发布;缺少相应工具时拒绝,写入前必须人工审批。"
    ],
    "name": "资料引用员"
  }
}$profiles$::jsonb;
    profile jsonb; document jsonb; source_key text;
BEGIN
    IF NEW.schema_version = 1 THEN
        IF NEW.responsibilities ? 'assembly' THEN
            RAISE EXCEPTION 'legacy template cannot claim M3 provenance' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.schema_version <> 2 OR jsonb_typeof(NEW.responsibilities) IS DISTINCT FROM 'object'
        OR NOT (NEW.responsibilities ?& ARRAY['items','assembly'])
        OR (NEW.responsibilities - ARRAY['items','assembly']) <> '{}'::jsonb THEN
        RAISE EXCEPTION 'unsupported template profile' USING ERRCODE = '23514';
    END IF;
    source_key := NEW.responsibilities->'assembly'->'platform_source'->>'key';
    profile := profiles->source_key;
    IF profile IS NULL OR NEW.name IS DISTINCT FROM profile->>'name'
        OR NEW.responsibilities->'items' IS DISTINCT FROM profile->'items'
        OR NEW.responsibilities->'assembly' IS DISTINCT FROM profile->'blueprint' THEN
        RAISE EXCEPTION 'platform template differs from controlled source'
            USING ERRCODE = '23514';
    END IF;
    document := jsonb_build_object('schema_version', 2, 'name', NEW.name,
        'responsibilities', NEW.responsibilities->'items',
        'blueprint', NEW.responsibilities->'assembly');
    IF encode(sha256(convert_to(gridcrew_m3_canonical_json(document), 'UTF8')), 'hex')
        IS DISTINCT FROM NEW.checksum THEN
        RAISE EXCEPTION 'platform template checksum mismatch'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_position_blueprint_validate BEFORE INSERT ON position_template_versions
    FOR EACH ROW EXECUTE FUNCTION gridcrew_validate_position_blueprint();

"""


def upgrade() -> None:
    _script(RELEASE_REFERENCE_V2)
    _script(TEMPLATE_PROFILE_GUARD)


def downgrade() -> None:
    _script("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM position_template_versions WHERE schema_version = 2) THEN
                RAISE EXCEPTION 'cannot discard M3 platform template history'
                    USING ERRCODE = '23514';
            END IF;
        END $$;
        DROP TRIGGER trg_position_blueprint_validate ON position_template_versions;
        DROP FUNCTION gridcrew_validate_position_blueprint();
    """)
    _script(
        RELEASE_REFERENCE_V2.replace(
            "SELECT checksum, schema_version INTO target_sha, target_schema\n"
            "                        FROM position_template_versions",
            "SELECT checksum INTO target_sha FROM position_template_versions",
        )
    )
