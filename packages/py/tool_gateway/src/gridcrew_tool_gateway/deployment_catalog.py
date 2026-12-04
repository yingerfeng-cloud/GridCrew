"""Build the shared deployed capability catalog from caller-supplied Workflow resources.

Composition roots provide their actual packaged Workflow directory. This adapter
never imports the Workflow runtime or accepts executable/ready flags from clients.
"""

import hashlib
from importlib.resources.abc import Traversable

from gridcrew_application.execution import (
    BUILTIN_TASK_CONTRACT_VERSION,
    BUILTIN_TASK_INPUT_SCHEMA,
    BUILTIN_TASK_OUTPUT_SCHEMA,
    BUILTIN_TASK_WORKFLOW,
    BUILTIN_TASK_WORKFLOW_BUILD,
)
from gridcrew_application.registry_resolution import DeploymentCatalog
from gridcrew_contracts.delivery_review import DELIVERY_REVIEW_SKILL_BINDING
from gridcrew_contracts.document_facts import DOCUMENT_FACT_SKILL_BINDING
from gridcrew_contracts.document_publications import (
    PUBLICATION_CONNECTOR_BINDING,
    PUBLICATION_TOOL_BINDING,
)
from gridcrew_contracts.document_tool_dispatches import DOCUMENT_TOOL_BINDING
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.registry import DeploymentBinding

from gridcrew_tool_gateway.delivery_review_bindings import delivery_review_binding
from gridcrew_tool_gateway.document_connector import document_connector_binding
from gridcrew_tool_gateway.document_fact_bindings import document_fact_binding
from gridcrew_tool_gateway.file_inspection_v2 import (
    file_inspection_v2_bindings,
    file_inspection_v2_dependency_requirements,
)
from gridcrew_tool_gateway.file_inspection_v3 import (
    file_inspection_v3_bindings,
    file_inspection_v3_dependency_requirements,
)
from gridcrew_tool_gateway.platform_tools import platform_bindings, platform_dependency_requirements
from gridcrew_tool_gateway.prior_fault_probe_v1 import (
    prior_fault_probe_binding_v1,
    prior_fault_probe_dependencies_v1,
)
from gridcrew_tool_gateway.publication_bindings import publication_bindings


def packaged_dependency_requirements() -> dict[
    tuple[AssetKind, str], tuple[tuple[AssetKind, str], ...]
]:
    return {
        **platform_dependency_requirements(),
        **file_inspection_v2_dependency_requirements(),
        **file_inspection_v3_dependency_requirements(),
        **prior_fault_probe_dependencies_v1(),
        (AssetKind.SKILL, DELIVERY_REVIEW_SKILL_BINDING): (),
        (AssetKind.SKILL, DOCUMENT_FACT_SKILL_BINDING): ((AssetKind.TOOL, DOCUMENT_TOOL_BINDING),),
        (AssetKind.TOOL, PUBLICATION_TOOL_BINDING): (
            (AssetKind.CONNECTOR, PUBLICATION_CONNECTOR_BINDING),
        ),
    }


def packaged_deployment_catalog(package: Traversable) -> DeploymentCatalog:
    source_files = (
        "task.py",
        "task_agent.py",
        "task_agent_reads.py",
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
            *publication_bindings(),
            *platform_bindings(),
            *file_inspection_v2_bindings(),
            *file_inspection_v3_bindings(),
            document_fact_binding(),
            delivery_review_binding(),
            prior_fault_probe_binding_v1(),
        ),
        required_dependencies=packaged_dependency_requirements(),
    )
