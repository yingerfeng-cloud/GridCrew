"""Typed Task contracts for packaged handlers, subject to Release and live authority."""

from gridcrew_application.agent_decisions import AgentCapabilityContract
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.document_facts import DocumentFactsInput, DocumentFactsOutput
from gridcrew_contracts.document_publications import (
    DocumentPublicationInput,
    DocumentPublicationReceipt,
)
from gridcrew_contracts.platform_skills import (
    DocumentCitationInput,
    DocumentCitationOutput,
    FileInspectionInput,
    FileInspectionOutput,
    FileVerificationOutput,
)

from gridcrew_tool_gateway.document_fact_bindings import document_fact_binding
from gridcrew_tool_gateway.platform_tools import (
    CITATION_SKILL_BINDING,
    DOCUMENT_TOOL_BINDING,
    FILE_SKILL_BINDING,
    FILE_TOOL_BINDING,
    platform_bindings,
)
from gridcrew_tool_gateway.publication_bindings import publication_bindings


def platform_agent_contracts() -> tuple[AgentCapabilityContract, ...]:
    types: dict[str, tuple[type[FrozenContract], type[FrozenContract]]] = {
        FILE_TOOL_BINDING: (FileInspectionInput, FileInspectionOutput),
        DOCUMENT_TOOL_BINDING: (DocumentReadInput, DocumentReadOutput),
        FILE_SKILL_BINDING: (FileInspectionInput, FileVerificationOutput),
        CITATION_SKILL_BINDING: (DocumentCitationInput, DocumentCitationOutput),
    }
    return tuple(
        AgentCapabilityContract(binding, *types[binding.binding_id], "read", 1)
        for binding in platform_bindings()
    )


def publication_agent_contracts() -> tuple[AgentCapabilityContract, ...]:
    """Isolated high-risk writes require real preview and original human approval."""
    return (
        AgentCapabilityContract(
            publication_bindings()[0],
            DocumentPublicationInput,
            DocumentPublicationReceipt,
            "write",
            3,
        ),
    )


def deployed_agent_contracts() -> tuple[AgentCapabilityContract, ...]:
    """One server-owned catalog for cognition, inputs, Tool execution and delivery.

    Catalog presence grants no capability, target, permission or approval. Each
    Task must pin the actual Registry closure and pass its current use checks.
    """
    return (
        *platform_agent_contracts(),
        *publication_agent_contracts(),
        AgentCapabilityContract(
            document_fact_binding(), DocumentFactsInput, DocumentFactsOutput, "read", 1
        ),
    )
