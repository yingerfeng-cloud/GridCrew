"""Exact optional publication implementations; not enabled in the deployed catalog yet."""

import hashlib
from importlib.resources import files

from gridcrew_contracts.document_publications import (
    PUBLICATION_CONNECTOR_BINDING,
    PUBLICATION_TOOL_BINDING,
    DocumentPublicationInput,
    DocumentPublicationIntent,
    DocumentPublicationLookup,
    DocumentPublicationMissing,
    DocumentPublicationPreview,
    DocumentPublicationReceipt,
    DocumentPublicationWrite,
)
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.registry import DeploymentBinding
from pydantic import TypeAdapter


def publication_bindings() -> tuple[DeploymentBinding, DeploymentBinding]:
    resources = (
        ("gridcrew_contracts", "document_publications.py"),
        ("gridcrew_application", "document_publications.py"),
        ("gridcrew_application", "connector_targets.py"),
        ("gridcrew_tool_gateway", "publication_bindings.py"),
        ("gridcrew_tool_gateway", "document_publications.py"),
    )
    sources = [
        {
            "path": package + "/" + name,
            "sha256": hashlib.sha256(files(package).joinpath(name).read_bytes()).hexdigest(),
        }
        for package, name in resources
    ]
    connector_input: TypeAdapter[
        DocumentPublicationIntent | DocumentPublicationWrite | DocumentPublicationLookup
    ] = TypeAdapter(
        DocumentPublicationIntent | DocumentPublicationWrite | DocumentPublicationLookup
    )
    connector_output: TypeAdapter[
        DocumentPublicationPreview | DocumentPublicationReceipt | DocumentPublicationMissing
    ] = TypeAdapter(
        DocumentPublicationPreview | DocumentPublicationReceipt | DocumentPublicationMissing
    )
    return (
        DeploymentBinding(
            AssetKind.TOOL,
            PUBLICATION_TOOL_BINDING,
            payload_checksum({"binding_id": PUBLICATION_TOOL_BINDING, "sources": sources}),
            payload_checksum(DocumentPublicationInput.model_json_schema()),
            payload_checksum(DocumentPublicationReceipt.model_json_schema()),
        ),
        DeploymentBinding(
            AssetKind.CONNECTOR,
            PUBLICATION_CONNECTOR_BINDING,
            payload_checksum({"binding_id": PUBLICATION_CONNECTOR_BINDING, "sources": sources}),
            payload_checksum(connector_input.json_schema()),
            payload_checksum(connector_output.json_schema()),
        ),
    )
