"""Server deployment catalog from existing packaged implementations, not API flags."""

from __future__ import annotations

import json
from importlib.resources import files
from typing import cast

from gridcrew_application.connector_targets import DOCUMENT_CONNECTOR_BINDING
from gridcrew_application.execution import (
    BUILTIN_TASK_INPUT_SCHEMA,
    BUILTIN_TASK_OUTPUT_SCHEMA,
)
from gridcrew_application.registry import RegistryNotReady
from gridcrew_application.registry_resolution import DependencyResolutionError, DeploymentCatalog
from gridcrew_contracts.assembly import CapabilitySchemasContract
from gridcrew_contracts.delivery_review import (
    DELIVERY_REVIEW_SKILL_BINDING,
    DeliveryReviewInput,
    DeliveryReviewOutput,
)
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.document_facts import (
    DOCUMENT_FACT_SKILL_BINDING,
    DocumentFactsInput,
    DocumentFactsOutput,
)
from gridcrew_contracts.document_publications import (
    PUBLICATION_CONNECTOR_BINDING,
    PUBLICATION_TOOL_BINDING,
    DocumentPublicationInput,
    DocumentPublicationReceipt,
    publication_protocol_schemas,
)
from gridcrew_contracts.file_inspection_v2 import (
    FILE_SKILL_BINDING_V2,
    FILE_TOOL_BINDING_V2,
    FileInspectionOutputV2,
    FileVerificationOutputV2,
)
from gridcrew_contracts.file_inspection_v3 import (
    FILE_SKILL_BINDING_V3,
    FILE_TOOL_BINDING_V3,
    FileInspectionInputV3,
    FileInspectionOutputV3,
    FileVerificationOutputV3,
)
from gridcrew_contracts.platform_skills import (
    DocumentCitationInput,
    DocumentCitationOutput,
    FileInspectionInput,
    FileInspectionOutput,
    FileVerificationOutput,
)
from gridcrew_contracts.prior_fault_observations import (
    PRIOR_FAULT_TOOL_BINDING_V1,
    PriorFaultObservationV1,
    PriorFaultProbeRequestV1,
)
from gridcrew_contracts.registry import (
    RegistryBindingRequirement,
    RegistryImplementationView,
    RegistryKind,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.registry import DeploymentBinding
from gridcrew_tool_gateway.deployment_catalog import (
    packaged_dependency_requirements,
    packaged_deployment_catalog,
)
from gridcrew_tool_gateway.platform_tools import (
    CITATION_SKILL_BINDING,
    DOCUMENT_TOOL_BINDING,
    FILE_SKILL_BINDING,
    FILE_TOOL_BINDING,
)


def server_deployment_catalog() -> DeploymentCatalog:
    return packaged_deployment_catalog(files("gridcrew_temporal_workflows"))


def describe_registry_implementation(binding: DeploymentBinding) -> RegistryImplementationView:
    """Describe the actual packaged contracts, without claiming live runtime verification."""
    descriptions: dict[str, tuple[str, str, object, object]] = {
        PRIOR_FAULT_TOOL_BINDING_V1: (
            "受控故障诊断",
            "仅用于有界只读诊断, 保留真实响应与未知状态; 不装入员工能力。",
            PriorFaultProbeRequestV1.model_json_schema(),
            PriorFaultObservationV1.model_json_schema(),
        ),
        "gridcrew.m2.file_verify.workflow.v1": (
            "文件核验流程",
            "受控文件核验流程。保留人工等待与可靠执行。",
            dict(BUILTIN_TASK_INPUT_SCHEMA),
            dict(BUILTIN_TASK_OUTPUT_SCHEMA),
        ),
        DOCUMENT_CONNECTOR_BINDING: (
            "只读资料连接器",
            "读取受控资料服务中的固定资料版本。",
            DocumentReadInput.model_json_schema(),
            DocumentReadOutput.model_json_schema(),
        ),
        PUBLICATION_CONNECTOR_BINDING: (
            "隔离文档发布连接器",
            "检查隔离目标并查询发布回执。实际写入仍须通过任务审批。",
            *publication_protocol_schemas(),
        ),
        PUBLICATION_TOOL_BINDING: (
            "隔离文档发布工具",
            "在隔离验收服务发布固定来源版本。执行须经真实预览、L3 人工审批与当前权限核验。",
            DocumentPublicationInput.model_json_schema(),
            DocumentPublicationReceipt.model_json_schema(),
        ),
        FILE_TOOL_BINDING: (
            "成果文件读取工具",
            "读取并核对已登记成果的固定文件版本。",
            FileInspectionInput.model_json_schema(),
            FileInspectionOutput.model_json_schema(),
        ),
        DOCUMENT_TOOL_BINDING: (
            "资料读取工具",
            "通过只读连接器读取受控资料。",
            DocumentReadInput.model_json_schema(),
            DocumentReadOutput.model_json_schema(),
        ),
        FILE_TOOL_BINDING_V2: (
            "成果文件结构核验工具",
            "读取固定成果版本并从真实根数组或records集合计算记录数;不采用自报数量。",
            FileInspectionInput.model_json_schema(),
            FileInspectionOutputV2.model_json_schema(),
        ),
        FILE_TOOL_BINDING_V3: (
            "成果文件事实核验工具 V3",
            "读取固定成果版本并提取指定的有界字段事实和结构数量。",
            FileInspectionInputV3.model_json_schema(),
            FileInspectionOutputV3.model_json_schema(),
        ),
        FILE_SKILL_BINDING: (
            "文件核验技能",
            "核对文件字节、摘要、大小与格式。",
            FileInspectionInput.model_json_schema(),
            FileVerificationOutput.model_json_schema(),
        ),
        CITATION_SKILL_BINDING: (
            "资料引用技能",
            "读取固定资料并生成可核对的来源引用。",
            DocumentCitationInput.model_json_schema(),
            DocumentCitationOutput.model_json_schema(),
        ),
        FILE_SKILL_BINDING_V2: (
            "文件结构核验技能",
            "核对真实字节、摘要、大小和结构数量;空集合为0,未支持结构保留未知。",
            FileInspectionInput.model_json_schema(),
            FileVerificationOutputV2.model_json_schema(),
        ),
        FILE_SKILL_BINDING_V3: (
            "文件事实核验技能 V3",
            "一次受控读取核对真实字节、摘要、大小、结构及指定字段事实。",
            FileInspectionInputV3.model_json_schema(),
            FileVerificationOutputV3.model_json_schema(),
        ),
        DOCUMENT_FACT_SKILL_BINDING: (
            "资料事实提取技能",
            "读取固定资料版本并按指定字段提取事实和记录数。保留来源回执。",
            DocumentFactsInput.model_json_schema(),
            DocumentFactsOutput.model_json_schema(),
        ),
        DELIVERY_REVIEW_SKILL_BINDING: (
            "交付复核技能",
            "比对成果与来源资料的数量、单位和时间并核验来源引用。差异与未知结果均保留。",
            DeliveryReviewInput.model_json_schema(),
            DeliveryReviewOutput.model_json_schema(),
        ),
    }
    description = descriptions.get(binding.binding_id)
    try:
        actual = server_deployment_catalog().lookup(binding.kind, binding.binding_id)
    except DependencyResolutionError:
        raise RegistryNotReady("Packaged implementation description is unavailable") from None
    if description is None or binding != actual:
        raise RegistryNotReady("Packaged implementation description is unavailable")
    name, summary, input_schema, output_schema = description
    if (
        payload_checksum(input_schema) != binding.input_schema_checksum
        or payload_checksum(output_schema) != binding.output_schema_checksum
    ):
        raise RegistryNotReady("Packaged implementation contract differs from its binding")
    requirements = packaged_dependency_requirements().get((binding.kind, binding.binding_id), ())
    return RegistryImplementationView(
        kind=cast(RegistryKind, binding.kind.value),
        binding_id=binding.binding_id,
        name=name,
        summary=summary,
        implementation_digest=binding.implementation_digest,
        schemas=CapabilitySchemasContract(
            input_schema_json=json.dumps(input_schema, ensure_ascii=False),
            output_schema_json=json.dumps(output_schema, ensure_ascii=False),
            input_schema_checksum=binding.input_schema_checksum,
            output_schema_checksum=binding.output_schema_checksum,
        ),
        workflow_type=binding.workflow_type,
        workflow_build_id=binding.workflow_build_id,
        workflow_contract_version=binding.workflow_contract_version,
        required_bindings=tuple(
            RegistryBindingRequirement(kind=cast(RegistryKind, kind.value), binding_id=key)
            for kind, key in requirements
        ),
    )
