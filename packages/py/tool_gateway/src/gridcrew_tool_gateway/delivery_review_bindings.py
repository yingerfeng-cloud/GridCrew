"""Additive pure review Skill; all source I/O belongs to prior governed Tool steps."""

import hashlib
from importlib.resources import files

from gridcrew_contracts.delivery_review import (
    DELIVERY_REVIEW_SKILL_BINDING,
    DeliveryReviewInput,
    DeliveryReviewOutput,
)
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.registry import DeploymentBinding


def delivery_review_binding() -> DeploymentBinding:
    resources = (
        ("gridcrew_contracts", "delivery_review.py"),
        ("gridcrew_contracts", "document_facts.py"),
        ("gridcrew_contracts", "document_connector.py"),
        ("gridcrew_contracts", "json_values.py"),
        ("gridcrew_application", "delivery_review.py"),
        ("gridcrew_application", "document_facts.py"),
        ("gridcrew_tool_gateway", "delivery_review_bindings.py"),
    )
    return DeploymentBinding(
        AssetKind.SKILL,
        DELIVERY_REVIEW_SKILL_BINDING,
        payload_checksum(
            {
                "binding_id": DELIVERY_REVIEW_SKILL_BINDING,
                "sources": [
                    {
                        "path": package + "/" + name,
                        "sha256": hashlib.sha256(
                            files(package).joinpath(name).read_bytes()
                        ).hexdigest(),
                    }
                    for package, name in resources
                ],
            }
        ),
        payload_checksum(DeliveryReviewInput.model_json_schema()),
        payload_checksum(DeliveryReviewOutput.model_json_schema()),
    )
