"""Three versioned synthetic acceptance roles copied into ordinary tenant template versions."""

from __future__ import annotations

import hashlib
from collections.abc import Set
from typing import Protocol

from gridcrew_contracts.employee_assembly import assembly_bytes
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
CITE = "gridcrew.m3.document.cite.skill.v1"
PUBLISH = "gridcrew.m3.document.publish.tool.v1"


class PlatformTemplateNotReady(PlatformApplicationError):
    code = "GC-PLATFORM-TEMPLATE-NOT-READY"
    status_code = 503


def platform_position_templates() -> tuple[PlatformPositionTemplate, ...]:
    common = "仅在隔离验收服务中预览已核验文档的发布;缺少相应工具时拒绝,写入前必须人工审批。"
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
        body = {
            "key": key,
            "version": 1,
            "name": name,
            "responsibilities": responsibilities,
            "prohibited_goals": (
                *prohibited,
                "禁止承接其他岗位的独立任务;复用底层技能不扩大岗位职责。",
            ),
            "escalation_rules": escalation,
            "capability_requirements": [
                *[
                    {"kind": "skill", "binding_id": binding, "purpose": "normal", "required": True}
                    for binding in skills
                ],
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
        return platform_position_templates()

    async def import_template(
        self,
        subject: AuthorizationSubject,
        payload: ImportPlatformPositionTemplateRequest,
        *,
        idempotency_key: str,
    ) -> PositionTemplateImportReceipt:
        context, decision = await self._require(subject, Action.POSITION_TEMPLATE_MANAGE)
        source = next(
            (v for v in platform_position_templates() if v.key == payload.source.key), None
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
