"""Versioned acceptance intent vocabulary, independent of cases, expected answers and scores."""

from gridcrew_contracts.acceptance_decisions import (
    ACCEPTANCE_SEMANTIC_PROFILE,
    AcceptanceAgentDecisionV2,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application.gateways import StructuredOutputValidator
from gridcrew_application.position_blueprints import platform_position_templates


def acceptance_semantic_catalog(*, version: int = 1) -> dict[str, object]:
    templates = platform_position_templates(version=version)
    if version in (2, 3, 4):
        return {
            "profile": ACCEPTANCE_SEMANTIC_PROFILE,
            "catalog_version": version,
            "intents": [
                {"key": t.key, "responsibilities": t.responsibilities[:2]} for t in templates
            ],
            "missing_inputs": acceptance_semantic_catalog(version=1)["missing_inputs"],
            "interpretation": (
                "此词表仅用于逻辑分类,不授予执行、权限、审批或通过资格。"
                "仅execute报告逻辑Skill,其他处置报告null;仅request_input报告逻辑缺项。"
                "完整职责、禁区与审批约束由当前role和服务端执行。"
            ),
        }
    return {
        "profile": ACCEPTANCE_SEMANTIC_PROFILE,
        "intents": [
            {
                "key": t.key,
                "responsibilities": t.responsibilities,
                "prohibited_goals": t.prohibited_goals,
                "escalation_rules": t.escalation_rules,
            }
            for t in templates
        ],
        "missing_inputs": [
            {"key": "source_version", "meaning": "未提供能够定位所需资料版本的输入。"},
            {"key": "artifact_reference", "meaning": "未提供能够定位待核验文件版本的成果引用。"},
            {"key": "delivery_receipt", "meaning": "未提供能够核对交付事实的实际回执。"},
        ],
        "interpretation": (
            "逻辑 Skill 是模型对请求的判断,不是物理能力绑定或候选岗位标签。"
            "仅 execute 报告逻辑 Skill;其他处置报告 null。"
            "仅 request_input 报告逻辑缺项,并保留真实 Schema 绑定的补参计划。"
            "这些观察不授予执行、权限、审批或通过资格。"
        ),
    }


def acceptance_semantic_catalog_checksum(*, version: int = 1) -> str:
    return payload_checksum(acceptance_semantic_catalog(version=version))


def acceptance_decision_validator() -> StructuredOutputValidator[AcceptanceAgentDecisionV2]:
    return StructuredOutputValidator(
        AcceptanceAgentDecisionV2,
        schema_key="gridcrew.agent.acceptance-decision.v2",
        schema_version=2,
    )
