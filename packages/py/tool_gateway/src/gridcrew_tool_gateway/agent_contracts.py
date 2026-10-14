"""Typed Agent planning catalog for the actual packaged read-only platform handlers."""

from gridcrew_application.agent_decisions import AgentCapabilityContract
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.platform_skills import (
    DocumentCitationInput,
    DocumentCitationOutput,
    FileInspectionInput,
    FileInspectionOutput,
    FileVerificationOutput,
)

from gridcrew_tool_gateway.platform_tools import (
    CITATION_SKILL_BINDING,
    DOCUMENT_TOOL_BINDING,
    FILE_SKILL_BINDING,
    FILE_TOOL_BINDING,
    platform_bindings,
)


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
