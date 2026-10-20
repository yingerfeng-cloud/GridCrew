"""An additive fact Skill binding; legacy platform v1 implementation digests stay fixed."""

import hashlib
from importlib.resources import files

from gridcrew_contracts.document_facts import (
    DOCUMENT_FACT_SKILL_BINDING,
    DocumentFactsInput,
    DocumentFactsOutput,
)
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.registry import DeploymentBinding


def document_fact_binding() -> DeploymentBinding:
    resources = (
        ("gridcrew_contracts", "document_facts.py"),
        ("gridcrew_contracts", "json_values.py"),
        ("gridcrew_contracts", "document_connector.py"),
        ("gridcrew_contracts", "document_tool_dispatches.py"),
        ("gridcrew_application", "document_facts.py"),
        ("gridcrew_application", "task_document_tools.py"),
        ("gridcrew_tool_gateway", "document_fact_bindings.py"),
        ("gridcrew_tool_gateway", "task_document_gateway.py"),
    )
    sources = [
        {
            "path": package + "/" + name,
            "sha256": hashlib.sha256(files(package).joinpath(name).read_bytes()).hexdigest(),
        }
        for package, name in resources
    ]
    return DeploymentBinding(
        AssetKind.SKILL,
        DOCUMENT_FACT_SKILL_BINDING,
        payload_checksum({"binding_id": DOCUMENT_FACT_SKILL_BINDING, "sources": sources}),
        payload_checksum(DocumentFactsInput.model_json_schema()),
        payload_checksum(DocumentFactsOutput.model_json_schema()),
    )
