"""Server deployment catalog from existing packaged implementations, not API flags."""

from __future__ import annotations

import hashlib
import json
from importlib.resources import files
from typing import cast

from gridcrew_application.connector_targets import DOCUMENT_CONNECTOR_BINDING
from gridcrew_application.execution import (
    BUILTIN_TASK_CONTRACT_VERSION,
    BUILTIN_TASK_INPUT_SCHEMA,
    BUILTIN_TASK_OUTPUT_SCHEMA,
    BUILTIN_TASK_WORKFLOW,
    BUILTIN_TASK_WORKFLOW_BUILD,
)
from gridcrew_application.registry import RegistryNotReady
from gridcrew_application.registry_resolution import DependencyResolutionError, DeploymentCatalog
from gridcrew_contracts.assembly import CapabilitySchemasContract
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.platform_skills import (
    DocumentCitationInput,
    DocumentCitationOutput,
    FileInspectionInput,
    FileInspectionOutput,
    FileVerificationOutput,
)
from gridcrew_contracts.registry import (
    RegistryBindingRequirement,
    RegistryImplementationView,
    RegistryKind,
)
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.registry import DeploymentBinding
from gridcrew_tool_gateway.document_connector import document_connector_binding
from gridcrew_tool_gateway.platform_tools import (
    CITATION_SKILL_BINDING,
    DOCUMENT_TOOL_BINDING,
    FILE_SKILL_BINDING,
    FILE_TOOL_BINDING,
    platform_bindings,
    platform_dependency_requirements,
)


def server_deployment_catalog() -> DeploymentCatalog:
    package = files("gridcrew_temporal_workflows")
    source_files = (
        "task.py",
        "task_agent.py",
        "task_agent_execution.py",
        "model_execution.py",
        "approval.py",
        "constants.py",
        "activity_policy.py",
        "continuation.py",
    )

    digest = payload_checksum(
        {
            "files": [
                {
                    "name": name,
                    "sha256": hashlib.sha256(package.joinpath(name).read_bytes()).hexdigest(),
                }
                for name in source_files
            ],
            "workflow_type": BUILTIN_TASK_WORKFLOW,
            "build_id": BUILTIN_TASK_WORKFLOW_BUILD,
            "contract_version": BUILTIN_TASK_CONTRACT_VERSION,
        }
    )
    # Entries are tied to packaged handlers and exact schemas, never client executable flags.
    return DeploymentCatalog(
        (
            DeploymentBinding(
                kind=AssetKind.WORKFLOW,
                binding_id="gridcrew.m2.file_verify.workflow.v1",
                implementation_digest=digest,
                input_schema_checksum=payload_checksum(dict(BUILTIN_TASK_INPUT_SCHEMA)),
                output_schema_checksum=payload_checksum(dict(BUILTIN_TASK_OUTPUT_SCHEMA)),
                workflow_type=BUILTIN_TASK_WORKFLOW,
                workflow_build_id=BUILTIN_TASK_WORKFLOW_BUILD,
                workflow_contract_version=BUILTIN_TASK_CONTRACT_VERSION,
            ),
            document_connector_binding(),
            *platform_bindings(),
        ),
        required_dependencies=platform_dependency_requirements(),
    )


def describe_registry_implementation(binding: DeploymentBinding) -> RegistryImplementationView:
    """Describe the actual packaged contracts, without claiming live runtime verification."""
    descriptions: dict[str, tuple[str, str, object, object]] = {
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
    requirements = platform_dependency_requirements().get((binding.kind, binding.binding_id), ())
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
