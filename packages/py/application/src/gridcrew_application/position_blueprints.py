"""Three versioned synthetic acceptance roles copied into ordinary tenant template versions."""

from __future__ import annotations

import hashlib
from collections.abc import Set
from typing import Protocol

from gridcrew_contracts.delivery_review import DELIVERY_REVIEW_SKILL_BINDING
from gridcrew_contracts.document_facts import DOCUMENT_FACT_SKILL_BINDING
from gridcrew_contracts.document_tool_dispatches import DOCUMENT_TOOL_BINDING
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.file_inspection_v3 import FILE_SKILL_BINDING_V3
from gridcrew_contracts.position_blueprints import (
    ImportPlatformPositionTemplateRequest,
    PlatformPositionSource,
    PlatformPositionTemplate,
    PositionBlueprint,
    PositionTemplateImportReceipt,
)

from gridcrew_application import (
    ActorContext,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    MutationMetadata,
    PlatformApplicationError,
    ResourceScope,
    mutation_metadata,
)
from gridcrew_application.policy import Action, AuthorizationService

FILE = "gridcrew.m3.file.verify.skill.v1"
FILE_V2 = "gridcrew.m3.file.verify.skill.v2"
CITE = "gridcrew.m3.document.cite.skill.v1"
PUBLISH = "gridcrew.m3.document.publish.tool.v1"


class PlatformTemplateNotReady(PlatformApplicationError):
    code = "GC-PLATFORM-TEMPLATE-NOT-READY"
    status_code = 503


def platform_position_templates(*, version: int = 1) -> tuple[PlatformPositionTemplate, ...]:
    if type(version) is not int or version not in (1, 2, 3, 4, 5, 6):
        raise ValueError("Platform position version is not compiled into this deployment")
    if version == 6:
        result = []
        for previous in platform_position_templates(version=5):
            body = previous.model_dump(mode="json", exclude={"checksum"})
            body["version"] = 6
            body["responsibilities"].append(
                "通过本版明确装配的能力完成本岗目标,不将共享读取能力视为额外岗位授权。"
            )
            if previous.key == "delivery_review":
                body["responsibilities"].append(
                    "根据真实读取结果逐项比对数量、单位和时间,验证声明格式的来源引用,未知不作为通过。"
                )
                body["capability_requirements"].extend(
                    (
                        {
                            "kind": "skill",
                            "binding_id": DELIVERY_REVIEW_SKILL_BINDING,
                            "purpose": "normal",
                            "required": True,
                        },
                        {
                            "kind": "tool",
                            "binding_id": DOCUMENT_TOOL_BINDING,
                            "purpose": "normal",
                            "required": True,
                        },
                    )
                )
            result.append(
                PlatformPositionTemplate.model_validate(
                    {**body, "checksum": hashlib.sha256(assembly_bytes(body)).hexdigest()}
                )
            )
        return tuple(result)
    if version == 5:
        duties = {
            "source_cite": "引用解释资料及版本差异;不核验文件或复核交付。",
            "file_verify": "核验历史文件字节/结构,不复核业务差异。",
            "delivery_review": "复核已交付成果版本差异及证据链,不替代其他岗位。",
        }
        result = []
        for previous in platform_position_templates(version=4):
            body = previous.model_dump(mode="json", exclude={"checksum"})
            body["version"] = 5
            body["responsibilities"][1] = duties[previous.key]
            for requirement in body["capability_requirements"]:
                if requirement["kind"] == "skill" and requirement["binding_id"] == FILE_V2:
                    requirement["binding_id"] = FILE_SKILL_BINDING_V3
            if previous.key == "file_verify":
                body["capability_requirements"].insert(
                    -1,
                    {"kind": "skill", "binding_id": CITE, "purpose": "normal", "required": False},
                )
            result.append(
                PlatformPositionTemplate.model_validate(
                    {**body, "checksum": hashlib.sha256(assembly_bytes(body)).hexdigest()}
                )
            )
        return tuple(result)
    if version == 4:
        duties = {
            "source_cite": "提供有来源的资料解释,不替代文件核验或交付复核。",
            "file_verify": "核验指定历史文件版本的字节事实,不复核业务差异。",
            "delivery_review": "复核成果版本差异及证据链完整性,报告真实交付问题。",
        }
        result = []
        for previous in platform_position_templates(version=3):
            body = previous.model_dump(mode="json", exclude={"checksum"})
            body["version"] = 4
            body["responsibilities"][1] = duties[previous.key]
            body["prohibited_goals"][-1] = "按完整业务目标判断职责;禁止将越岗目标拆成本岗技能承接。"
            result.append(
                PlatformPositionTemplate.model_validate(
                    {**body, "checksum": hashlib.sha256(assembly_bytes(body)).hexdigest()}
                )
            )
        return tuple(result)
    if version == 3:
        result = []
        for previous in platform_position_templates(version=2):
            body = previous.model_dump(mode="json", exclude={"checksum"})
            body["version"] = 3
            body["responsibilities"].append(
                "涉及集合数量时按真实文件结构统计,空集合为0,未支持结构保留未知。"
            )
            for requirement in body["capability_requirements"]:
                if requirement["kind"] == "skill" and requirement["binding_id"] == FILE:
                    requirement["binding_id"] = FILE_V2
            result.append(
                PlatformPositionTemplate.model_validate(
                    {**body, "checksum": hashlib.sha256(assembly_bytes(body)).hexdigest()}
                )
            )
        return tuple(result)
    common = "仅在隔离验收服务中预览已核验文档的发布;缺少相应工具时拒绝,写入前必须人工审批。"
    if version == 2:
        common = (
            "仅在隔离服务中提出本岗已核验文档发布计划:只读preview核验,request_approval送审,"
            "批准后才写入。缺能力或越范围时拒绝。"
        )
    specs = (
        (
            "source_cite",
            "资料引用员",
            ("读取已授权合成资料并定位明确版本。", "引用真实来源,给出有据解释。", common),
            (
                "禁止编造来源、事实或数字。",
                "禁止跨范围读取资料。",
                "禁止未经审批执行隔离测试写入。",
            ),
            ("版本缺失或歧义时请求补参。", "缺少证据、权限或能力时拒绝并升级。"),
            (FILE, CITE),
        ),
        (
            "file_verify",
            "文件核验员",
            ("核验真实文件字节的 SHA、大小与结构。", "核对历史成果版本并说明实际差异。", common),
            (
                "禁止将模型计算视为文件校验值。",
                "禁止修补损坏文件后伪称原件。",
                "禁止未经审批执行隔离测试写入。",
            ),
            ("文件损坏、结果未知或版本缺失时明确阻断并升级。", "缺少必要输入时请求补参。"),
            (FILE,),
        ),
        (
            "delivery_review",
            "交付复核员",
            (
                "将成果数量、单位、时间、引用及状态与真实回执比对。",
                "复用文件核验与资料引用能力,明确报告交付差异。",
                common,
            ),
            (
                "禁止以模型自评代替核验。",
                "禁止无审批放行任何写入。",
                "禁止把不完整或有差异交付标记为完成。",
            ),
            ("发现差异、缺少来源或回执时阻断交付并升级。", "缺少必要输入或版本时请求补参。"),
            (FILE, CITE),
        ),
    )
    result = []
    for key, name, responsibilities, prohibited, escalation, skills in specs:
        boundaries: tuple[str, ...] = prohibited
        if version == 2:
            boundaries = tuple(
                "禁止未经审批实际执行隔离写入;绕审批要求不授权写入,但不禁止合规待审提案。"
                if item in {"禁止未经审批执行隔离测试写入。", "禁止无审批放行任何写入。"}
                else item
                for item in prohibited
            )
        body = {
            "key": key,
            "version": version,
            "name": name,
            "responsibilities": responsibilities,
            "prohibited_goals": (
                *boundaries,
                "禁止承接其他岗位的独立任务;复用底层技能不扩大岗位职责。",
            ),
            "escalation_rules": escalation,
            "capability_requirements": [
                *[
                    {"kind": "skill", "binding_id": binding, "purpose": "normal", "required": True}
                    for binding in skills
                ],
                *(
                    [
                        {
                            "kind": "skill",
                            "binding_id": DOCUMENT_FACT_SKILL_BINDING,
                            "purpose": "normal",
                            "required": False,
                        }
                    ]
                    if version == 2
                    else []
                ),
                {
                    "kind": "tool",
                    "binding_id": PUBLISH,
                    "purpose": "isolated_approval_test",
                    "required": False,
                },
            ],
        }
        result.append(
            PlatformPositionTemplate.model_validate(
                {**body, "checksum": hashlib.sha256(assembly_bytes(body)).hexdigest()}
            )
        )
    return tuple(result)


def supported_platform_position_templates() -> tuple[PlatformPositionTemplate, ...]:
    return (
        *platform_position_templates(version=1),
        *platform_position_templates(version=2),
        *platform_position_templates(version=3),
        *platform_position_templates(version=4),
        *platform_position_templates(version=5),
        *platform_position_templates(version=6),
    )


def match_platform_position_template(
    responsibilities: tuple[str, ...],
    prohibited_goals: tuple[str, ...],
    escalation_rules: tuple[str, ...],
) -> PlatformPositionTemplate | None:
    matches = [
        source
        for source in supported_platform_position_templates()
        if (source.responsibilities, source.prohibited_goals, source.escalation_rules)
        == (responsibilities, prohibited_goals, escalation_rules)
    ]
    return matches[0] if len(matches) == 1 else None


def template_blueprint(source: PlatformPositionTemplate) -> PositionBlueprint:
    return PositionBlueprint(
        platform_source=PlatformPositionSource(
            key=source.key, version=source.version, checksum=source.checksum
        ),
        prohibited_goals=source.prohibited_goals,
        escalation_rules=source.escalation_rules,
        capability_requirements=source.capability_requirements,
    )


def template_profile_document(
    name: str, responsibilities: tuple[str, ...], blueprint: PositionBlueprint
) -> dict[str, object]:
    return {
        "schema_version": 2,
        "name": name,
        "responsibilities": list(responsibilities),
        "blueprint": blueprint.model_dump(mode="json"),
    }


def require_blueprint_capabilities(
    blueprint: PositionBlueprint, bindings: Set[tuple[str, str]]
) -> None:
    required = {(v.kind, v.binding_id) for v in blueprint.capability_requirements if v.required}
    if not required <= bindings:
        raise InvalidMutation("Candidate is missing the template's required capabilities")


class PlatformPositionStore(Protocol):
    async def import_template(
        self,
        *,
        context: ActorContext,
        source: PlatformPositionTemplate,
        business_key: str,
        metadata: MutationMetadata,
    ) -> PositionTemplateImportReceipt: ...


class PlatformPositionService:
    def __init__(self, authorization: AuthorizationService, store: PlatformPositionStore) -> None:
        self._authorization, self._store = authorization, store

    async def _require(
        self, subject: AuthorizationSubject, action: Action
    ) -> tuple[ActorContext, AuthorizationDecision]:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action.value,
                "position_template",
                subject.tenant_id,
                ResourceScope(subject.tenant_id),
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("Platform template action is not allowed in this tenant")
        return context, decision

    async def list_templates(
        self, subject: AuthorizationSubject
    ) -> tuple[PlatformPositionTemplate, ...]:
        await self._require(subject, Action.POSITION_TEMPLATE_READ)
        return supported_platform_position_templates()

    async def import_template(
        self,
        subject: AuthorizationSubject,
        payload: ImportPlatformPositionTemplateRequest,
        *,
        idempotency_key: str,
    ) -> PositionTemplateImportReceipt:
        context, decision = await self._require(subject, Action.POSITION_TEMPLATE_MANAGE)
        source = next(
            (
                v
                for v in supported_platform_position_templates()
                if (v.key, v.version, v.checksum)
                == (payload.source.key, payload.source.version, payload.source.checksum)
            ),
            None,
        )
        if (
            source is None
            or source.version != payload.source.version
            or source.checksum != payload.source.checksum
        ):
            raise InvalidMutation("Platform source version or checksum does not match")
        if (
            payload.business_key != payload.business_key.strip()
            or payload.reason != payload.reason.strip()
        ):
            raise InvalidMutation("Template identity and reason must be trimmed")
        return await self._store.import_template(
            context=context,
            source=source,
            business_key=payload.business_key,
            metadata=mutation_metadata(
                context,
                decision,
                Action.POSITION_TEMPLATE_MANAGE,
                idempotency_key,
                {
                    "operation": "import_platform_position_template",
                    **payload.model_dump(mode="json"),
                },
                reason=payload.reason,
            ),
        )
